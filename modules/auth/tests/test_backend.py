"""! @file
@brief The auth core's hooks for sign-in modules: password backends picked by the
mode (and the local fallback when the mode's module is not loaded), login provider
buttons, external users and group sync through a text account field."""
import pytest

import modules.auth.auth as auth_core


@pytest.fixture
def backends(app):
    """! @brief Auth on; a fake password backend "fake"; everything undone afterwards."""
    auth = app._authmgr
    seen = []

    def fake(username, password):
        seen.append(username)
        if password != "remote":
            return None
        return auth.upsert_external_user(username, "fake", "Remote " + username, None)

    auth.password_backends["fake"] = fake
    app.state["auth"]["enabled"] = True
    try:
        yield auth, seen
    finally:
        auth.password_backends.pop("fake", None)
        # the refused logins here must not lock the test client's IP for later tests
        auth_core._LOGIN_FAILS.clear()
        auth_core._CLIENT_FAILS.clear()
        app.state["auth"]["mode"] = "local"
        app.state["auth"]["enabled"] = False
        for n in ("be_local", "be_remote"):
            u = auth.get_user(n)
            if u is not None:
                auth.delete_user(u["id"])


def _login(app, user, pw):
    return app.app.test_client().post("/api/auth/login", json={"username": user, "password": pw})


def test_mode_picks_the_backend(app, backends):
    auth, seen = backends
    auth.create_local_user("be_local", "pw")
    app.state["auth"]["mode"] = "fake"
    assert _login(app, "be_local", "pw").status_code == 401          # backend only
    r = _login(app, "be_remote", "remote")
    assert r.status_code == 200 and r.get_json()["user"]["source"] == "fake"
    app.state["auth"]["mode"] = "both"
    assert _login(app, "be_local", "pw").status_code == 200          # backend, then local
    app.state["auth"]["mode"] = "local"
    seen.clear()
    assert _login(app, "be_remote", "remote").status_code == 401
    assert seen == []                                                 # never asked


def test_mode_without_its_module_falls_back_to_local(app, backends):
    auth, _ = backends
    auth.create_local_user("be_local", "pw")
    app.state["auth"]["mode"] = "not_loaded"
    assert auth.local_accounts_on()
    assert _login(app, "be_local", "pw").status_code == 200


def test_disabled_account_refused_whatever_the_backend_says(app, backends):
    auth, _ = backends
    app.state["auth"]["mode"] = "fake"
    uid = _login(app, "be_remote", "remote").get_json()["user"]["id"]
    auth.update_user(uid, disabled=True)
    assert _login(app, "be_remote", "remote").status_code == 401


def test_backend_name_rules(host):
    for bad in ("local", "both", "", "a b"):
        with pytest.raises(ValueError):
            host.register_password_backend(bad, lambda u, p: None)


def test_external_user_and_group_sync(app, backends):
    auth, _ = backends
    with pytest.raises(ValueError):
        auth.upsert_external_user("bad name", "fake")
    u = auth.upsert_external_user("be_remote", "fake", "R", "r@test", is_admin=True)
    assert u["source"] == "fake" and u["is_admin"]
    u = auth.upsert_external_user("be_remote", "fake", None, None)    # None leaves the flag
    assert u["is_admin"] and u["display_name"] == "R"
    auth_core.register_account_field("be_dir_group", "Dir group", kind="text", scopes=("group",))
    g1 = auth.create_group("be_g1", extra={"be_dir_group": "Team-A"})
    g2 = auth.create_group("be_g2")
    try:
        assert auth.group_ids_matching("be_dir_group", ["team-a", "x"]) == [g1["id"]]
        auth.set_user_groups(u["id"], [g2["id"]])                    # by hand
        auth.sync_external_groups(u["id"], "fake", [g1["id"]])
        assert set(auth.user_group_ids(u["id"])) == {g1["id"], g2["id"]}
        auth.sync_external_groups(u["id"], "fake", [])
        assert auth.user_group_ids(u["id"]) == [g2["id"]]            # hand-set stays
    finally:
        auth.delete_group(g1["id"]); auth.delete_group(g2["id"])
        auth_core._ACCOUNT_FIELDS.pop("be_dir_group", None)


def test_password_change_names_the_source(app, backends):
    auth, _ = backends
    app.state["auth"]["mode"] = "fake"
    c = app.app.test_client()
    r = c.post("/api/auth/login", json={"username": "be_remote", "password": "remote"})
    r = c.post("/api/auth/password", json={"old_password": "x", "new_password": "y"},
               headers={"X-CSRF-Token": r.get_json()["csrf"]})
    assert r.status_code == 400 and "fake" in r.get_json()["error"]


def test_account_field_texts_are_translated(monkeypatch):
    """A field's label / help / option labels come from <module>.account_fields.<key>."""
    auth_core.register_account_field("be_tr", "Fallback", help="Help", options=[{"value": "a", "label": "A"}],
                                     module_id="bemod")
    seen = {}

    def tr(key, default):
        seen[key] = default
        return "T:" + key
    monkeypatch.setattr(auth_core, "_TRANSLATE", tr)
    try:
        f = next(x for x in auth_core.account_fields() if x["key"] == "be_tr")
        assert f["label"] == "T:bemod.account_fields.be_tr.label"
        assert f["help"] == "T:bemod.account_fields.be_tr.help"
        assert f["options"][0]["label"] == "T:bemod.account_fields.be_tr.options.a"
        assert seen["bemod.account_fields.be_tr.label"] == "Fallback"   # the literal is the fallback
    finally:
        auth_core._ACCOUNT_FIELDS.pop("be_tr", None)