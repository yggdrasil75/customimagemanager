"""! @file
@brief Changing the password: the caller's session stays, every other one ends, and a
request signed in with an API key (no session of its own) works the same way."""
import pytest

NAME = "pw_user"


@pytest.fixture
def account(app):
    auth = app._authmgr
    app.state["auth"]["enabled"] = True
    if auth.get_user("pw_admin") is None:
        auth.create_local_user("pw_admin", "pw", is_admin=True)
    auth.create_local_user(NAME, "old", role="custom", perms={"data.upload": "write"})
    yield auth
    for n in (NAME, "pw_admin"):
        auth.delete_user(auth.get_user(n)["id"])
    app.state["auth"]["enabled"] = False


def _login(client, pw):
    r = client.post("/api/auth/login", json={"username": NAME, "password": pw})
    assert r.status_code == 200, r.get_json()
    return {"X-CSRF-Token": r.get_json()["csrf"]}


def test_with_an_api_key(app, account):
    browser, phone = app.app.test_client(), app.app.test_client()
    csrf = _login(browser, "old")
    r = browser.post("/api/auth/keys/create", headers=csrf, json={"name": "k", "perms": {"data.upload": "write"}})
    if r.status_code == 404:
        pytest.skip("api_keys module off")
    bearer = {"Authorization": "Bearer " + r.get_json()["key"]}
    r = phone.post("/api/auth/password", headers=bearer, json={"old_password": "nope", "new_password": "new"})
    assert r.status_code == 403
    r = phone.post("/api/auth/password", headers=bearer, json={"old_password": "old", "new_password": "new"})
    assert r.status_code == 200, r.get_data(as_text=True)
    assert browser.get("/api/auth/me").status_code == 401, "every session is signed out"
    _login(browser, "new")


def test_with_a_session(app, account):
    mine, other = app.app.test_client(), app.app.test_client()
    csrf = _login(mine, "old")
    _login(other, "old")
    r = mine.post("/api/auth/password", headers=csrf, json={"old_password": "old", "new_password": "new"})
    assert r.status_code == 200
    assert mine.get("/api/auth/me").status_code == 200 and other.get("/api/auth/me").status_code == 401
