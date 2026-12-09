"""! @file
@brief Single sign-on: the protocol checks (PKCE, ID token claims), and the whole
sign-in against a fake provider - discovery, state cookie, code exchange, account
creation and linking by subject, name collisions, allowed / admin groups, group sync."""
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import pytest

import modules.oidc.module as oidc_mod
from modules.oidc import protocol

ISSUER = "https://idp.example.test/realms/home"


# -- protocol ----------------------------------------------------------------
def test_pkce_s256():
    v, c = protocol.new_pkce()
    assert 43 <= len(v) <= 128
    assert c == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def _claims(**kw):
    c = {"iss": ISSUER, "aud": "cim", "exp": time.time() + 300, "nonce": "n1", "sub": "abc"}
    c.update(kw)
    return c


def test_id_token_checks():
    protocol.check_id_token(_claims(), issuer=ISSUER, client_id="cim", nonce="n1")
    protocol.check_id_token(_claims(aud=["cim", "other"], azp="cim"), issuer=ISSUER, client_id="cim", nonce="n1")
    protocol.check_id_token(_claims(iss="whatever"), issuer="", client_id="cim", nonce="n1")
    for bad in (_claims(iss="https://evil"), _claims(aud="other"), _claims(aud=["cim", "x"]),
                _claims(exp=time.time() - 3600), _claims(nonce="n2"), _claims(exp=None)):
        with pytest.raises(ValueError):
            protocol.check_id_token(bad, issuer=ISSUER, client_id="cim", nonce="n1")


def test_jwt_and_claim_helpers():
    tok = "x." + base64.urlsafe_b64encode(json.dumps({"a": {"b": [1]}}).encode()).decode().rstrip("=") + ".y"
    assert protocol.jwt_claims(tok) == {"a": {"b": [1]}}
    for bad in ("nope", "a.b", "a.!!!.c"):
        with pytest.raises(ValueError):
            protocol.jwt_claims(bad)
    assert protocol.claim({"realm_access": {"roles": ["x"]}}, "realm_access.roles") == ["x"]
    assert protocol.claim({"a": 1}, "a.b") is None
    assert protocol.as_list("a, b c") == ["a", "b", "c"]
    assert protocol.as_list(["a", " ", 3]) == ["a", "3"]
    assert protocol.as_list(None) == []


# -- a fake provider ---------------------------------------------------------
def _jwt(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return enc({"alg": "RS256"}) + "." + enc(claims) + ".sig"


class _Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.text = body, status, json.dumps(body)

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeIdP:
    """! @brief Stands in for `requests` in the module: discovery, token, userinfo."""

    def __init__(self):
        self.user = {"sub": "u-1", "preferred_username": "sso_alice", "name": "Alice",
                     "email": "alice@example.test", "groups": ["family"]}
        self.nonce = None
        self.token_calls = []
        self.id_token_extra = {}

    def get(self, url, timeout=None, headers=None):
        if url == ISSUER + "/.well-known/openid-configuration":
            return _Resp({"issuer": ISSUER,
                          "authorization_endpoint": ISSUER + "/auth",
                          "token_endpoint": ISSUER + "/token",
                          "userinfo_endpoint": ISSUER + "/userinfo",
                          "token_endpoint_auth_methods_supported": ["client_secret_basic"]})
        if url == ISSUER + "/userinfo":
            assert headers["Authorization"] == "Bearer at-1"
            return _Resp(dict(self.user))
        return _Resp({}, 404)

    def post(self, url, data=None, auth=None, timeout=None, headers=None):
        assert url == ISSUER + "/token"
        self.token_calls.append({"data": data, "auth": auth})
        claims = {"iss": ISSUER, "aud": "cim", "exp": time.time() + 300, "nonce": self.nonce,
                  "sub": self.user["sub"], **self.id_token_extra}
        return _Resp({"access_token": "at-1", "token_type": "Bearer", "id_token": _jwt(claims)})


@pytest.fixture
def idp(app, host, monkeypatch):
    """! @brief Auth on, SSO configured against FakeIdP; accounts and links undone afterwards."""
    fake = FakeIdP()
    monkeypatch.setattr(oidc_mod, "requests", fake)
    auth = app._authmgr
    before = {k: host.config.get(k) for k, *_ in oidc_mod.SETTINGS}
    app.state["auth"]["enabled"] = True
    app.state["auth"]["mode"] = "local"
    if auth.get_user("sso_admin") is None:
        auth.create_local_user("sso_admin", "pw", is_admin=True)
    for k, v in {"oidc_enabled": True, "oidc_issuer": ISSUER, "oidc_client_id": "cim",
                 "oidc_client_secret": "s3cret", "oidc_redirect_base": "https://cim.example.test",
                 "oidc_scopes": "openid profile email groups", "oidc_auto_create": True,
                 "oidc_link_existing": False, "oidc_allowed_groups": "", "oidc_admin_group": ""}.items():
        host.set_config(k, v, save=False)
    groups = []
    try:
        yield fake, auth, groups
    finally:
        for k, v in before.items():
            host.config[k] = v
        db = auth._db()
        db.execute("DELETE FROM oidc_links")
        for n in ("sso_alice", "sso_alice2", "sso_bob", "sso_admin", "alice@example.test"):
            u = auth.get_user(n)
            if u is not None:
                auth.delete_user(u["id"])
        for gid in groups:
            auth.delete_group(gid)
        db.commit()
        app.state["auth"]["enabled"] = False


def _sign_in(app, fake, state_override=None, drop_cookie=False):
    """! @brief Run the browser side: /login -> (provider) -> /callback. Returns
    (client, callback response)."""
    c = app.app.test_client()
    r = c.get("/api/oidc/login")
    assert r.status_code == 302, r.get_data(as_text=True)
    loc = urlparse(r.headers["Location"])
    q = {k: v[0] for k, v in parse_qs(loc.query).items()}
    assert loc.geturl().startswith(ISSUER + "/auth?")
    assert q["client_id"] == "cim" and q["code_challenge_method"] == "S256"
    assert q["redirect_uri"] == "https://cim.example.test/api/oidc/callback"
    fake.nonce = q["nonce"]
    if drop_cookie:
        c.delete_cookie(oidc_mod.STATE_COOKIE, path="/api/oidc/")
    r = c.get("/api/oidc/callback", query_string={"code": "code-1", "state": state_override or q["state"]})
    return c, r


def _error_of(r):
    assert r.status_code == 302
    loc = urlparse(r.headers["Location"])
    assert loc.path == "/login", r.headers["Location"]
    return parse_qs(loc.query)["error"][0]


def test_button_only_when_configured(app, host, idp):
    c = app.app.test_client()
    assert any(p["id"] == "oidc" and p["url"] == "/api/oidc/login"
               for p in c.get("/api/auth/config").get_json()["providers"])
    host.config["oidc_enabled"] = False
    assert c.get("/api/auth/config").get_json()["providers"] == []
    assert "not set up" in _error_of(c.get("/api/oidc/login"))


def test_sign_in_creates_and_links(app, idp):
    fake, auth, groups = idp
    grp = auth.create_group("sso_family", role="viewer", extra={"oidc_group": "Family"})
    groups.append(grp["id"])
    c, r = _sign_in(app, fake)
    assert r.status_code == 302 and r.headers["Location"].endswith("/")
    me = c.get("/api/auth/me").get_json()["user"]
    assert me["username"] == "sso_alice" and me["source"] == "oidc"
    assert me["display_name"] == "Alice" and me["email"] == "alice@example.test"
    assert me["is_admin"] is False
    assert grp["id"] in me["group_ids"]            # "family" claim matched "Family"
    # PKCE verifier and the secret went to the token endpoint (basic, as discovery offers)
    call = fake.token_calls[-1]
    assert call["auth"] == ("cim", "s3cret") and call["data"]["code_verifier"]
    assert "client_secret" not in call["data"]

    # the provider renames the user: same account, found by subject
    fake.user["preferred_username"] = "sso_alice2"
    fake.user["groups"] = []
    c2, r2 = _sign_in(app, fake)
    me2 = c2.get("/api/auth/me").get_json()["user"]
    assert me2["id"] == me["id"] and me2["username"] == "sso_alice"
    assert grp["id"] not in me2["group_ids"]        # left the provider group
    assert auth.get_user("sso_alice2") is None


def test_state_is_bound_to_the_browser(app, idp):
    fake, *_ = idp
    _, r = _sign_in(app, fake, state_override="forged")
    assert "expired" in _error_of(r)
    _, r = _sign_in(app, fake, drop_cookie=True)
    assert "expired" in _error_of(r)


def test_nonce_mismatch_refused(app, idp):
    fake, auth, _ = idp
    fake.id_token_extra = {"nonce": "replayed"}
    _, r = _sign_in(app, fake)
    assert "could not be completed" in _error_of(r)
    assert auth.get_user("sso_alice") is None


def test_name_collision_needs_link_existing(app, host, idp):
    fake, auth, _ = idp
    fake.user["preferred_username"] = "sso_admin"   # a local admin's name
    _, r = _sign_in(app, fake)
    assert "already exists" in _error_of(r)
    host.set_config("oidc_link_existing", True, save=False)
    c, r = _sign_in(app, fake)
    me = c.get("/api/auth/me").get_json()["user"]
    assert me["username"] == "sso_admin" and me["source"] == "local" and me["is_admin"]
    # a second provider account claiming the same name can't take the linked account
    fake.user["sub"] = "u-2"
    _, r = _sign_in(app, fake)
    assert "already exists" in _error_of(r)


def test_auto_create_off_and_allowed_groups(app, host, idp):
    fake, auth, _ = idp
    host.set_config("oidc_auto_create", False, save=False)
    assert "no account" in _error_of(_sign_in(app, fake)[1])
    host.set_config("oidc_auto_create", True, save=False)
    host.set_config("oidc_allowed_groups", "staff, admins", save=False)
    assert "not allowed" in _error_of(_sign_in(app, fake)[1])
    assert auth.get_user("sso_alice") is None
    fake.user["groups"] = ["Staff"]
    c, r = _sign_in(app, fake)
    assert c.get("/api/auth/me").get_json()["user"]["username"] == "sso_alice"


def test_admin_group_and_disabled(app, host, idp):
    fake, auth, _ = idp
    host.set_config("oidc_admin_group", "admins", save=False)
    fake.user["groups"] = ["admins"]
    c, _ = _sign_in(app, fake)
    assert c.get("/api/auth/me").get_json()["user"]["is_admin"] is True
    fake.user["groups"] = []
    c, _ = _sign_in(app, fake)
    me = c.get("/api/auth/me").get_json()["user"]
    assert me["is_admin"] is False
    auth.update_user(me["id"], disabled=True)
    assert "disabled" in _error_of(_sign_in(app, fake)[1])


def test_unverified_email_not_used_as_name(app, idp):
    fake, auth, _ = idp
    fake.user["preferred_username"] = "not valid name"   # spaces: not a username
    fake.user["email_verified"] = False
    assert "no usable username" in _error_of(_sign_in(app, fake)[1])
    fake.user["email_verified"] = True
    c, _ = _sign_in(app, fake)
    assert c.get("/api/auth/me").get_json()["user"]["username"] == "alice@example.test"


def test_deleting_the_account_drops_the_link(app, idp):
    fake, auth, _ = idp
    c, _ = _sign_in(app, fake)
    uid = c.get("/api/auth/me").get_json()["user"]["id"]
    auth.delete_user(uid)
    assert auth._db().execute("SELECT COUNT(*) n FROM oidc_links WHERE user_id=?", (uid,)).fetchone()["n"] == 0