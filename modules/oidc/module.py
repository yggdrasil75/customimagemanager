import secrets
import threading
import time
from urllib.parse import urlencode, urlparse

import requests
from flask import redirect, request

from . import protocol

MANIFEST = {
    "id":          "oidc",
    "name":        "Single sign-on (OIDC / OAuth2)",
    "version":     "1.0.2",
    "description": "Sign in with an OpenID Connect or OAuth2 provider (Keycloak, Authentik, Entra ID, Google, GitHub, ...).",
    "core":        False,
    "requires":    ["auth"],
    "pip":         [],
    "pip_optional": ["cryptography"],
    "assets":      [],
    "default_enabled": False,
}

SOURCE = "oidc"
TAB = "oidc"
## @brief The group account field holding the provider's group name.
GROUP_FIELD = "oidc_group"
## @brief Cookie binding a started sign-in to the browser that started it.
STATE_COOKIE = "cim_oidc_state"
## @brief Seconds a started sign-in stays valid.
STATE_TTL = 600
HTTP_TIMEOUT = 15
DISCOVERY_TTL = 3600
PREFIX = "/api/oidc/"


def _text(v):
    """! @brief A trimmed string."""
    return str(v or "").strip()


def _url(v):
    """! @brief An http(s) URL without a trailing slash, or ""."""
    v = _text(v).rstrip("/")
    if v and urlparse(v).scheme not in ("http", "https"):
        raise ValueError("must be an http(s) URL")
    return v


## @brief (key, default, validator, label, kind, help) for every setting.
SETTINGS = [
    ("oidc_enabled", False, bool, "Enable single sign-on", "toggle",
     "Shows the sign-in button on the login page."),
    ("oidc_label", "", _text, "Button text", "text", "Empty: \"Sign in with SSO\" in each user's language."),
    ("oidc_issuer", "", _url, "Issuer URL", "text",
     "e.g. https://auth.example.com/realms/home; its /.well-known/openid-configuration "
     "supplies the endpoints. Leave empty for plain OAuth2 and fill in the URLs below."),
    ("oidc_client_id", "", _text, "Client ID", "text", ""),
    ("oidc_client_secret", "", lambda v: str(v or ""), "Client secret", "text",
     "Empty for a public client (PKCE only)."),
    ("oidc_scopes", "openid profile email", lambda v: " ".join(_text(v).split()) or "openid",
     "Scopes", "text", "Add \"groups\" when the provider only sends groups for that scope."),
    ("oidc_redirect_base", "", _url, "Public URL of this server", "text",
     "e.g. https://photos.example.com. Empty: taken from the request (behind a proxy, set it)."),
    ("oidc_authorize_url", "", _url, "Authorize URL (optional)", "text", "Overrides discovery."),
    ("oidc_token_url", "", _url, "Token URL (optional)", "text", "Overrides discovery."),
    ("oidc_userinfo_url", "", _url, "Userinfo URL (optional)", "text", "Overrides discovery."),
    ("oidc_token_auth", "auto", lambda v: _text(v) if _text(v) in ("auto", "basic", "post") else "auto",
     "Client authentication", "select",
     "How the secret is sent to the token endpoint; auto uses basic when the provider lists it."),
    ("oidc_subject_claim", "sub", lambda v: _text(v) or "sub", "Subject claim", "text",
     "The provider's stable user id (GitHub: id)."),
    ("oidc_username_claim", "preferred_username", lambda v: _text(v) or "preferred_username",
     "Username claim", "text", "GitHub: login. Falls back to the email when it is not a valid username."),
    ("oidc_name_claim", "name", _text, "Display name claim", "text", ""),
    ("oidc_email_claim", "email", _text, "Email claim", "text", ""),
    ("oidc_groups_claim", "groups", _text, "Groups claim", "text",
     "A dotted path works for nested claims (Keycloak roles: realm_access.roles)."),
    ("oidc_allowed_groups", "", lambda v: ", ".join(protocol.as_list(v)), "Allowed groups", "text",
     "Comma-separated; when set, only members of one of them may sign in."),
    ("oidc_admin_group", "", _text, "Admin group", "text",
     "Members are admins and others are not; empty leaves the admin flag to Settings > Users."),
    ("oidc_auto_create", True, bool, "Create accounts on first sign-in", "toggle",
     "Off: only accounts already linked (or linked by name, below) may sign in."),
    ("oidc_link_existing", False, bool, "Link existing accounts by username", "toggle",
     "The first SSO sign-in takes over the account with the same username. Only with a "
     "provider that controls usernames (your own Keycloak / Authentik), never a public one."),
]


def register(host):
    """! @brief Settings, the links table, the login button and the two public routes."""
    authmgr, audit, log = host.core.authmgr, host.core.audit, host.logger
    cfg = host.config

    def tr(key, **params):
        """! @brief This module's text `key` ("oidc.<key>" in locales/) in the request's language."""
        return host.core.t("oidc." + key, None, **params)

    host.add_settings_tab(TAB, "Single sign-on", icon="", admin_only=True, group="server")
    for key, default, validate, label, kind, help_ in SETTINGS:
        host.add_config_key(key, default=default, validate=validate, tab=TAB, secret=key == "oidc_client_secret")
        extra = {"options": [{"value": v, "label": v} for v in ("auto", "basic", "post")]} \
            if kind == "select" else {}
        host.add_settings_field(key=key, label=label, kind=kind, pane=TAB, help=help_ or None, **extra)
    host.add_account_field(GROUP_FIELD, "SSO group", kind="text", scopes=("group",),
                           help="Members of this provider group (the groups claim) join it at SSO sign-in")
    host.add_table("""
        CREATE TABLE IF NOT EXISTS oidc_links (
            provider    TEXT NOT NULL,
            subject     TEXT NOT NULL,
            user_id     INTEGER NOT NULL,
            created     REAL,
            last_login  REAL,
            PRIMARY KEY (provider, subject)
        );
        CREATE INDEX IF NOT EXISTS idx_oidc_links_user ON oidc_links(user_id);""", kind="state")
    host.add_public_prefix(PREFIX)
    db = host.db

    # -- provider endpoints ---------------------------------------------------
    discovery = {}   # issuer -> (document, fetched at)
    disc_lock = threading.Lock()

    def discover(issuer, force=False):
        """! @brief The issuer's discovery document (cached for an hour)."""
        with disc_lock:
            hit = discovery.get(issuer)
            if hit and not force and time.time() - hit[1] < DISCOVERY_TTL:
                return hit[0]
        r = requests.get(issuer + "/.well-known/openid-configuration", timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        doc = r.json()
        if not isinstance(doc, dict) or not doc.get("authorization_endpoint"):
            raise ValueError("the discovery document has no authorization_endpoint")
        with disc_lock:
            discovery[issuer] = (doc, time.time())
        return doc

    def endpoints(force=False):
        """! @brief {authorize, token, userinfo, issuer, auth_methods, provider}; the
        URLs set by hand win over discovery.
        @throws ValueError / requests errors when the provider can not be used.
        """
        issuer = cfg.get("oidc_issuer") or ""
        doc = discover(issuer, force) if issuer else {}
        ep = {
            "authorize": cfg.get("oidc_authorize_url") or doc.get("authorization_endpoint") or "",
            "token": cfg.get("oidc_token_url") or doc.get("token_endpoint") or "",
            "userinfo": cfg.get("oidc_userinfo_url") or doc.get("userinfo_endpoint") or "",
            # the iss the ID token must carry: the discovery document's own
            "issuer": doc.get("issuer") or issuer,
            "auth_methods": doc.get("token_endpoint_auth_methods_supported") or [],
        }
        if not ep["authorize"] or not ep["token"]:
            raise ValueError("no authorize / token endpoint: set the issuer or both URLs")
        # what provider-side subjects belong to in oidc_links
        ep["provider"] = ep["issuer"] or ep["token"]
        return ep

    def configured():
        """! @brief Turned on, with a client id and a way to find the endpoints."""
        return bool(cfg.get("oidc_enabled") and cfg.get("oidc_client_id")
                    and (cfg.get("oidc_issuer") or (cfg.get("oidc_authorize_url") and cfg.get("oidc_token_url"))))

    def redirect_uri():
        """! @brief This server's callback URL, as registered with the provider."""
        base = cfg.get("oidc_redirect_base") or ""
        if not base:
            proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
            scheme = proto if proto in ("http", "https") else request.scheme
            base = f"{scheme}://{request.host}"
        return base + PREFIX + "callback"

    host.register_login_provider(lambda: [{
        "id": SOURCE, "label": cfg.get("oidc_label") or tr("ui.button"),
        "url": PREFIX + "login"}] if configured() else [])

    # -- started sign-ins -------------------------------------------------------
    pending = {}     # state -> {verifier, nonce, at}
    pending_lock = threading.Lock()

    def remember(state, entry):
        """! @brief Keep a started sign-in; stale and excess ones are dropped."""
        now = time.time()
        with pending_lock:
            for k in [k for k, v in pending.items() if now - v["at"] > STATE_TTL]:
                pending.pop(k, None)
            if len(pending) > 2000:  # a flood of abandoned starts: drop the oldest
                for k in sorted(pending, key=lambda k: pending[k]["at"])[:1000]:
                    pending.pop(k, None)
            pending[state] = entry

    def take(state):
        """! @brief The started sign-in for `state`, once; None when unknown or stale."""
        with pending_lock:
            entry = pending.pop(state, None)
        if entry is None or time.time() - entry["at"] > STATE_TTL:
            return None
        return entry

    def fail(key, detail=None, **params):
        """! @brief Back to the login page showing the text msg.<key>; `detail` only in the log."""
        log.warning(f"oidc sign-in failed: {key}" + (f" ({detail})" if detail else ""))
        audit("login_failed", f"oidc: {key} ip={request.remote_addr}")
        resp = redirect("/login?" + urlencode({"error": tr("msg." + key, **params)}))
        resp.delete_cookie(STATE_COOKIE, path=PREFIX)
        return resp

    def secure():
        """! @brief The request reached us over https (directly or through a proxy)."""
        return request.is_secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"

    @host.route(PREFIX + "login")
    def _login():
        """! @brief Start a sign-in: remember state / nonce / PKCE, go to the provider."""
        if not configured():
            return fail("not_set")
        try:
            ep = endpoints()
        except Exception as e:
            return fail("unreachable", e)
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        verifier, challenge = protocol.new_pkce()
        remember(state, {"verifier": verifier, "nonce": nonce, "at": time.time()})
        resp = redirect(protocol.authorize_url(
            ep["authorize"], client_id=cfg["oidc_client_id"], redirect_uri=redirect_uri(),
            scopes=cfg.get("oidc_scopes") or "openid", state=state, nonce=nonce, challenge=challenge))
        # SameSite=Lax: sent on the provider's top-level redirect back to the callback
        resp.set_cookie(STATE_COOKIE, state, max_age=STATE_TTL, path=PREFIX,
                        httponly=True, samesite="Lax", secure=secure())
        return resp

    # -- the callback -----------------------------------------------------------
    def exchange(ep, code, verifier):
        """! @brief The token response for an authorization code."""
        data = {"grant_type": "authorization_code", "code": code,
                "redirect_uri": redirect_uri(), "code_verifier": verifier,
                "client_id": cfg["oidc_client_id"]}
        secret = cfg.get("oidc_client_secret") or ""
        how = cfg.get("oidc_token_auth") or "auto"
        if how == "auto":
            how = "basic" if "client_secret_basic" in ep["auth_methods"] else "post"
        auth = None
        if secret and how == "basic":
            auth = (cfg["oidc_client_id"], secret)
        elif secret:
            data["client_secret"] = secret
        r = requests.post(ep["token"], data=data, auth=auth, timeout=HTTP_TIMEOUT,
                          headers={"Accept": "application/json"})
        if r.status_code >= 400:
            raise ValueError(f"token endpoint answered {r.status_code}: {r.text[:300]}")
        tok = r.json()
        if not isinstance(tok, dict) or tok.get("error"):
            raise ValueError(f"token endpoint error: {tok.get('error') if isinstance(tok, dict) else tok!r}")
        return tok

    def claims_of(ep, tok, nonce):
        """! @brief The user's claims: the checked ID token, then userinfo on top."""
        claims = {}
        id_sub = None
        if tok.get("id_token"):
            claims = protocol.jwt_claims(tok["id_token"])
            protocol.check_id_token(claims, issuer=ep["issuer"] if cfg.get("oidc_issuer") else "",
                                    client_id=cfg["oidc_client_id"], nonce=nonce)
            id_sub = claims.get("sub")
        elif "openid" in (cfg.get("oidc_scopes") or "").split():
            raise ValueError("the provider sent no id_token for an openid scope")
        if ep["userinfo"] and tok.get("access_token"):
            r = requests.get(ep["userinfo"], timeout=HTTP_TIMEOUT,
                             headers={"Authorization": "Bearer " + tok["access_token"],
                                      "Accept": "application/json"})
            r.raise_for_status()
            info = r.json()
            if not isinstance(info, dict):
                raise ValueError("userinfo is not an object")
            # OIDC Core 5.3.2: userinfo about someone else is a substitution attack
            if id_sub is not None and info.get("sub") is not None and str(info["sub"]) != str(id_sub):
                raise ValueError("userinfo sub does not match the id_token")
            claims.update(info)
        if not claims:
            raise ValueError("no id_token and no userinfo endpoint: nothing says who signed in")
        return claims

    def username_from(claims):
        """! @brief A valid local username from the claims: the username claim, else the
        email (only when the provider does not say it is unverified)."""
        names = [protocol.claim(claims, cfg.get("oidc_username_claim") or "preferred_username")]
        if claims.get("email_verified") is not False:
            names.append(protocol.claim(claims, cfg.get("oidc_email_claim") or "email"))
        for name in names:
            u = authmgr.external_username(name) if isinstance(name, str) else None
            if u:
                return u
        return None

    def linked_user(provider, subject):
        """! @brief The account linked to (provider, subject); a dangling link is dropped."""
        r = db().execute("SELECT user_id FROM oidc_links WHERE provider=? AND subject=?",
                         (provider, subject)).fetchone()
        if r is None:
            return None
        u = db().execute("SELECT * FROM auth_users WHERE id=?", (r["user_id"],)).fetchone()
        if u is None:
            unlink(provider, subject)
        return u

    def link(provider, subject, user_id):
        """! @brief Link a provider identity to a local account."""
        conn = db()
        conn.execute("INSERT OR REPLACE INTO oidc_links(provider,subject,user_id,created,last_login) "
                     "VALUES(?,?,?,?,?)", (provider, subject, user_id, time.time(), time.time()))
        conn.commit()

    def unlink(provider, subject):
        """! @brief Forget a provider identity's link."""
        conn = db()
        conn.execute("DELETE FROM oidc_links WHERE provider=? AND subject=?", (provider, subject))
        conn.commit()

    def resolve(provider, subject, claims, groups, is_admin):
        """! @brief The local account for a provider identity, created or linked as the
        settings allow.
        @return (user row, None) or (None, (msg key, params)) for the login page.
        """
        email = protocol.claim(claims, cfg.get("oidc_email_claim") or "email")
        if claims.get("email_verified") is False:
            email = None
        email = email if isinstance(email, str) else None
        name = protocol.claim(claims, cfg.get("oidc_name_claim") or "name")
        name = name if isinstance(name, str) else None

        row = linked_user(provider, subject)
        if row is None:
            username = username_from(claims)
            if not username:
                return None, ("no_username", {})
            existing = authmgr.get_user(username)
            taken = existing is not None and db().execute(
                "SELECT 1 FROM oidc_links WHERE provider=? AND user_id=?",
                (provider, existing["id"])).fetchone() is not None
            if existing is not None and (taken or not cfg.get("oidc_link_existing")):
                return None, ("name_taken", {"username": username})
            if existing is None and not cfg.get("oidc_auto_create"):
                return None, ("no_account", {})
            row = authmgr.upsert_external_user(username, SOURCE, name, email, is_admin=is_admin)
            link(provider, subject, row["id"])
            audit("oidc_linked", f"user={username!r} provider={provider!r} new={existing is None}")
        else:
            row = authmgr.upsert_external_user(row["username"], SOURCE, name, email, is_admin=is_admin)
            conn = db()
            conn.execute("UPDATE oidc_links SET last_login=? WHERE provider=? AND subject=?",
                         (time.time(), provider, subject))
            conn.commit()
        try:
            authmgr.sync_external_groups(row["id"], SOURCE, authmgr.group_ids_matching(GROUP_FIELD, groups))
        except Exception as e:  # a group sync problem never blocks the sign-in
            log.error(f"oidc group sync for {row['username']} failed: {e}")
        return authmgr.get_user(row["username"]), None

    @host.route(PREFIX + "callback")
    def _callback():
        """! @brief The provider's redirect back: check, exchange, sign in."""
        state = request.args.get("state", "")
        cookie = request.cookies.get(STATE_COOKIE, "")
        entry = take(state) if state else None
        if entry is None or not cookie or not secrets.compare_digest(cookie, state):
            return fail("expired")
        if request.args.get("error"):
            return fail("refused",
                        f"{request.args.get('error')}: {request.args.get('error_description', '')}")
        code = request.args.get("code")
        if not code or not configured():
            return fail("no_code")
        try:
            ep = endpoints()
            claims = claims_of(ep, exchange(ep, code, entry["verifier"]), entry["nonce"])
        except Exception as e:
            return fail("incomplete", e)

        subject = protocol.claim(claims, cfg.get("oidc_subject_claim") or "sub")
        if subject is None or str(subject).strip() == "":
            return fail("no_subject", "missing subject claim")
        subject = str(subject)
        groups = protocol.as_list(protocol.claim(claims, cfg.get("oidc_groups_claim") or "groups"))
        allowed = {g.lower() for g in protocol.as_list(cfg.get("oidc_allowed_groups"))}
        if allowed and not allowed & {g.lower() for g in groups}:
            return fail("not_allowed", f"groups={groups}")
        admin_group = (cfg.get("oidc_admin_group") or "").strip().lower()
        is_admin = (admin_group in {g.lower() for g in groups}) if admin_group else None

        try:
            row, msg = resolve(ep["provider"], subject, claims, groups, is_admin)
        except Exception as e:
            return fail("incomplete", e)
        if row is None:
            return fail(msg[0], **msg[1])
        if row["disabled"]:
            return fail("disabled")
        resp = redirect("/")
        authmgr.start_session(resp, row)
        resp.delete_cookie(STATE_COOKIE, path=PREFIX)
        audit("login", f"user={row['username']!r} via=oidc ip={request.remote_addr}")
        return resp

    # -- account lifecycle ------------------------------------------------------
    def drop_links(user_id=None, **_):
        """! @brief user.deleted: the account's provider links go with it."""
        if user_id is None:
            return
        conn = db()
        conn.execute("DELETE FROM oidc_links WHERE user_id=?", (int(user_id),))
        conn.commit()

    host.on("user.deleted", drop_links)

    # -- the settings tab: what to register at the provider, and a check -------
    def view():
        """! @brief The status rows at the top of Settings > Single sign-on."""
        links = db().execute("SELECT COUNT(*) n FROM oidc_links").fetchone()["n"]
        rows = [{"label": tr("ui.callback_url"), "value": redirect_uri()},
                {"label": tr("ui.status"), "value": tr("ui.on") if configured() else tr("ui.off"),
                 "tone": "ok" if configured() else "muted"},
                {"label": tr("ui.linked"), "value": str(links)}]
        return {"rows": rows}

    def test(_body):
        """! @brief Read the provider's endpoints again with the saved settings."""
        try:
            ep = endpoints(force=True)
        except Exception as e:
            return {"success": False, "error": tr("msg.check_failed", error=str(e))}
        return {"message": tr("msg.check_ok", authorize=ep["authorize"], token=ep["token"],
                              userinfo=ep["userinfo"] or tr("ui.none"))}

    host.add_settings_section(TAB, "status", title="Provider", status=view,
                              actions=[{"id": "test", "label": "Check provider", "run": test,
                                        "title": "Read the provider's endpoints with the saved settings (save first)"}],
                              placement="top")