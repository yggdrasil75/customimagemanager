"""! @file
@brief LDAP as a module: the password backend through the login route (directory
answers faked), the admin group, group sync through the "LDAP group DN" field, the
empty-password guard, the "ldap" service, and the one-time moves of auth.ldap
settings and old auth_groups.ldap_dn values."""
import pytest

import modules.auth.auth as auth_core
import modules.ldap.module as ldap_mod

DIRECTORY = {"ldap_server": "ldap://dir.test", "ldap_base_dn": "dc=test",
             "ldap_admin_group_dn": "CN=Admins,DC=test"}


@pytest.fixture
def ldap_settings(host):
    """! @brief The module's settings restored after the test."""
    keys = [k for k, *_ in ldap_mod.SETTINGS]
    before = {k: host.config.get(k) for k in keys}
    yield
    for k, v in before.items():
        host.set_config(k, v, save=False)


@pytest.fixture
def directory(app, host, monkeypatch, ldap_settings):
    """! @brief Auth on in ldap mode, the directory faked by `check`; undone afterwards."""
    people = {}          # username -> (password, info)

    def fake_check(c, username, password, log):
        assert c["server"] == "ldap://dir.test"          # the module's own settings reach it
        hit = people.get(username)
        if hit is None or not password or hit[0] != password:
            return None
        return dict(hit[1])

    monkeypatch.setattr(ldap_mod, "check", fake_check)
    auth = app._authmgr
    for k, v in DIRECTORY.items():
        host.set_config(k, v, save=False)
    app.state["auth"].update({"enabled": True, "mode": "ldap"})
    groups = []
    try:
        yield people, auth, groups
    finally:
        app.state["auth"].update({"enabled": False, "mode": "local"})
        # the refused logins here must not lock the test client's IP for later tests
        auth_core._LOGIN_FAILS.clear()
        auth_core._CLIENT_FAILS.clear()
        for n in ("ld_ann", "ld_local"):
            u = auth.get_user(n)
            if u is not None:
                auth.delete_user(u["id"])
        for gid in groups:
            auth.delete_group(gid)


def _login(app, user, pw):
    return app.app.test_client().post("/api/auth/login", json={"username": user, "password": pw})


def test_ldap_sign_in_creates_and_syncs(app, directory):
    people, auth, groups = directory
    grp = auth.create_group("ld_photographers", role="uploader",
                            extra={"ldap_dn": "CN=Photo,OU=Groups,DC=test"})
    groups.append(grp["id"])
    people["ld_ann"] = ("pw", {"display_name": "Ann", "email": "ann@test",
                               "member_of": ["cn=photo,ou=groups,dc=test", "CN=Admins,DC=test"]})
    r = _login(app, "ld_ann", "pw")
    assert r.status_code == 200, r.get_json()
    u = r.get_json()["user"]
    assert u["source"] == "ldap" and u["display_name"] == "Ann" and u["is_admin"] is True
    assert grp["id"] in u["group_ids"]
    # left the admin group and the photo group in the directory
    people["ld_ann"] = ("pw", {"display_name": "Ann", "email": "ann@test", "member_of": []})
    u = _login(app, "ld_ann", "pw").get_json()["user"]
    assert u["is_admin"] is False and grp["id"] not in u["group_ids"]
    assert _login(app, "ld_ann", "wrong").status_code == 401


def test_ldap_mode_skips_local_and_both_falls_back(app, directory):
    people, auth, _ = directory
    auth.create_local_user("ld_local", "pw")
    assert _login(app, "ld_local", "pw").status_code == 401          # ldap only
    app.state["auth"]["mode"] = "both"
    assert _login(app, "ld_local", "pw").status_code == 200          # directory, then local


def test_no_admin_group_leaves_the_flag(app, host, directory):
    people, auth, _ = directory
    host.set_config("ldap_admin_group_dn", "", save=False)
    people["ld_ann"] = ("pw", {"member_of": []})
    uid = _login(app, "ld_ann", "pw").get_json()["user"]["id"]
    auth.update_user(uid, is_admin=True)
    assert _login(app, "ld_ann", "pw").get_json()["user"]["is_admin"] is True


def test_service_says_when_ldap_is_in_use(app, host, directory):
    svc = host.get_service("ldap")
    assert svc["active"]() and svc["settings"]()["base_dn"] == "dc=test"
    app.state["auth"]["mode"] = "local"
    assert not svc["active"]()
    app.state["auth"]["mode"] = "both"
    host.set_config("ldap_server", "", save=False)
    assert not svc["active"]()


def test_empty_password_never_binds(host):
    # an empty password is an unauthenticated bind on many directories: refused first
    assert ldap_mod.check({"server": "ldap://unreachable.invalid", "base_dn": "dc=x",
                           "user_dn_template": "uid={username}"}, "anyone", "", host.logger) is None


def test_auth_ldap_settings_move_once(app, host, ldap_settings, monkeypatch):
    monkeypatch.setattr(host, "save_config", lambda: None)
    before = dict(app.state["auth"])
    host.set_config("ldap_server", "", save=False)
    host.set_config("ldap_bind_password", "", save=False)
    app.state["auth"]["ldap"] = {"server": "ldap://old.test", "base_dn": "dc=old",
                                 "bind_password": "s", "start_tls": True, "attr_username": "uid"}
    try:
        copied = ldap_mod.migrate_settings(host)
        assert "ldap_server" in copied and "ldap_bind_password" in copied
        assert "ldap_start_tls" not in copied                         # equal to the default
        assert host.config["ldap_server"] == "ldap://old.test" and host.config["ldap_base_dn"] == "dc=old"
        assert "ldap" not in app.state["auth"]                         # moved, not copied
        assert app.state["auth"]["mode"] == before["mode"]             # the rest of auth stays
        assert ldap_mod.migrate_settings(host) == []                   # once
    finally:
        app.state["auth"].clear()
        app.state["auth"].update({k: v for k, v in before.items() if k != "ldap"})


def test_old_group_dn_column_is_moved(app):
    auth = app._authmgr
    db = auth._db()
    if "ldap_dn" not in {r[1] for r in db.execute("PRAGMA table_info(auth_groups)")}:
        db.execute("ALTER TABLE auth_groups ADD COLUMN ldap_dn TEXT")   # as earlier versions made it
    grp = auth.create_group("ld_legacy", extra={})
    kept = auth.create_group("ld_kept", extra={"ldap_dn": "CN=New,DC=test"})
    try:
        db.execute("UPDATE auth_groups SET ldap_dn=? WHERE id IN (?, ?)", ("CN=Old,DC=test", grp["id"], kept["id"]))
        db.commit()
        assert ldap_mod.migrate_group_dns(db, auth) == 1
        assert auth.group_ids_matching("ldap_dn", ["cn=old,dc=test"]) == [grp["id"]]
        assert auth.group_ids_matching("ldap_dn", ["CN=New,DC=test"]) == [kept["id"]]  # its own value wins
        assert ldap_mod.migrate_group_dns(db, auth) == 0                  # once
    finally:
        auth.delete_group(grp["id"])
        auth.delete_group(kept["id"])


def test_group_field_texts_come_from_the_catalog(app):
    """The group DN field's label is this module's account_fields.ldap_dn, in the user's language."""
    c = app.app.test_client()
    fields = {f["key"]: f for f in c.get("/api/auth/groups").get_json()["account_fields"]}
    assert fields["ldap_dn"]["kind"] == "text"
    assert fields["ldap_dn"]["label"] == app.catalog.t("ldap.account_fields.ldap_dn.label", "en")