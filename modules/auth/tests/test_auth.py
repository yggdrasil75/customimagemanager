"""! @file
@brief gallery-dl logins: saved secrets (password, cookies) are never sent back to the
forms, so a save with the box left blank keeps what is on file instead of erasing it."""
import json

import pytest

pytest.importorskip("gallery_dl")


@pytest.fixture
def saved_auth(host):
    before = json.loads(json.dumps(host.config.get("gdl_auth") or {}))
    yield
    host.set_config("gdl_auth", before, save=False)


def _auth(host, site):
    return (host.config.get("gdl_auth") or {}).get(site) or {}


def _save(client, site, auth):
    r = client.post("/api/gdl/config", json={"site": site, "auth": auth})
    assert r.status_code == 200 and r.get_json()["success"]


def test_blank_cookies_keep_what_is_on_file(client, host, saved_auth):
    _save(client, "testsite", {"method": "cookies_text", "cookies_text": "sid=abc; csrf=x"})
    # the Fetch panel saves again: its cookie box comes back empty
    _save(client, "testsite", {"method": "cookies_text", "cookies_text": ""})
    _save(client, "testsite", {"method": "cookies_text"})
    assert _auth(host, "testsite")["cookies_text"] == "sid=abc; csrf=x"
    # new cookies still replace the old ones
    _save(client, "testsite", {"method": "cookies_text", "cookies_text": "sid=new"})
    assert _auth(host, "testsite")["cookies_text"] == "sid=new"


def test_blank_password_keeps_what_is_on_file(client, host, saved_auth):
    _save(client, "testsite", {"method": "userpass", "username": "me", "password": "pw"})
    _save(client, "testsite", {"method": "userpass", "username": "me", "password": ""})
    a = _auth(host, "testsite")
    assert a["password"] == "pw" and a["username"] == "me"