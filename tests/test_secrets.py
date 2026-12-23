"""! @file
@brief Secrets (settings declared secret=True, sealed columns): never sent to a front end,
sealed in app_config.json, readable again, kept through a lost key, and sealed on the
first start for an install that predates it."""
import json
import os

import pytest

import common
from cimtest import run_app

CANARY = "canary-Zx81-secret"
## @brief The same for the one that must be a real X25519 key (32 bytes, base64url).
CANARY_KEY = "Y2FuYXJ5LWNhbmFyeS1jYW5hcnktY2FuYXJ5LTMyYnk"
## @brief What a login, a token or a key is called: a setting named so must be declared secret.
SECRET_NAMES = ("_password", "_secret", "_token", "_private_key", "oai_key", "oai_verify_key", "kobold_chat_key",
                "kaggle_key", "metasrc_acoustid_key", "metasrc_comicvine_key", "metasrc_gelbooru_key",
                "metasrc_googlebooks_key", "metasrc_isbndb_key", "metasrc_lastfm_key", "metasrc_saucenao_key",
                "metasrc_tmdb_key", "metasrc_tmdb_tv_key")


def _saved():
    with open("app_config.json", encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def filled(app, host):
    """! @brief Every secret setting holding a canary (a nested one for the dict settings)."""
    reg = app.modules.config
    old = {k: host.config.get(k) for k in reg.secret_keys()}
    for k, v in old.items():
        host.config[k] = {"danbooru": {"method": "userpass", "username": "me", "password": CANARY}} \
            if k == "gdl_auth" else {"danbooru": ["a.b=" + CANARY]} if k == "gdl_opts" \
            else CANARY_KEY if k == "family_share_private_key" else CANARY
    yield list(old)
    host.config.update(old)
    app.save_config()


def test_every_setting_named_like_a_secret_is_one(app):
    reg = app.modules.config
    plain = [d["key"] for d in reg.status() if d["key"].endswith(SECRET_NAMES) and not reg.is_secret(d["key"])]
    assert not plain, f"declare with secret=True: {plain}"


def test_no_route_sends_a_secret(app, client, filled):
    """! @brief Every GET route without parameters, signed in as an admin. gdl_opts are lines the
    user edits in the Fetch sites form, so they do come back there."""
    app.state["gdl_opts"] = {}
    leaks, asked = [], 0
    for rule in app.app.url_map.iter_rules():
        if rule.arguments or "GET" not in rule.methods or "stream" in rule.rule:
            continue
        r = client.get(rule.rule)
        if r.is_streamed and r.mimetype.startswith(("image/", "video/", "multipart/", "text/event")):
            continue
        asked += 1
        if any(c.encode() in r.get_data() for c in (CANARY, CANARY_KEY)):
            leaks.append(rule.rule)
    assert asked > 50 and not leaks, leaks


def test_a_field_says_only_that_it_is_set(client, app, filled):
    fields = [f for f in client.get("/api/modules").get_json()["settings_fields"]
              if app.modules.config.is_secret(f["key"])]
    assert fields and all(f["kind"] == "password" and f["value"] == "" and f["is_set"] is True for f in fields)


def test_the_settings_file_holds_them_sealed(app, filled):
    app.save_config()
    text = _saved()
    assert CANARY not in text and CANARY_KEY not in text
    cfg = json.loads(text)
    for k in filled:
        assert common.is_sealed(cfg[k]) and common.unseal(cfg[k]) == app.state[k], k
    if os.name == "posix":
        assert os.stat(common.key_path()).st_mode & 0o077 == 0


def test_saving_a_setting(app, client, host):
    key = next((k for k in ("oai_key", "email_smtp_password") if app.modules.config.is_secret(k)), None)
    if key is None:
        pytest.skip("no module with a secret setting")
    try:
        assert client.post("/api/update_settings", json={key: "s3cret"}).get_json()["errors"] == {}
        assert host.config[key] == "s3cret" and "s3cret" not in _saved()
        client.post("/api/update_settings", json={key: ""})
        assert host.config[key] == "" and json.loads(_saved())[key] == ""
    finally:
        client.post("/api/update_settings", json={key: ""})


def test_api_keys_are_cleaned():
    assert common.clean_api_key("  abc-123\n") == "abc-123"
    assert common.clean_api_key(None) == common.clean_api_key("   ") == ""
    for bad in ("two words", "line\nbreak", "caf\u00e9"):
        with pytest.raises(ValueError):
            common.clean_api_key(bad)


def test_box(tmp_path, monkeypatch):
    use = lambda p: monkeypatch.setattr(common, "key_path", lambda: str(p))
    use(tmp_path / "a" / "k")
    assert common.unseal("plain") == "plain" and common.unseal(None) is None
    a, b = common.seal({"x": "\u00e9"}), common.seal({"x": "\u00e9"})
    assert a != b and common.unseal(a) == {"x": "\u00e9"}
    use(tmp_path / "other")
    with pytest.raises(common.SealError):       # no key: never made just to read
        common.unseal(a)
    assert not (tmp_path / "other").exists()
    common.seal(1)
    with pytest.raises(common.SealError):       # another key
        common.unseal(a)
    (tmp_path / "broken").write_text("not a key")
    use(tmp_path / "broken")
    with pytest.raises(common.SealError):
        common.seal(1)
    assert (tmp_path / "broken").read_text() == "not a key", "a damaged key file is left alone"


def test_without_cryptography_secrets_are_stored_as_they_are(monkeypatch, tmp_path):
    """! @brief cryptography is optional: seal() then hands the value back, unseal() reads it."""
    monkeypatch.setattr(common, "key_path", lambda: str(tmp_path / "k"))
    monkeypatch.setattr(common, "HAVE_CRYPTO", False)
    assert common.seal({"a": 1}) == {"a": 1} and common.seal("pw") == "pw" and common.unseal("pw") == "pw"
    assert not (tmp_path / "k").exists()


def test_first_start_seals_and_a_lost_key_loses_nothing(tmp_path):
    """! @brief An older plain file is sealed at the start; with the key gone the setting is
    empty, its sealed text survives a save, and it reads again once the key is back."""
    script = """
        import json, os
        cfg = json.load(open("app_config.json"))
        cfg.update(json.load(open("extra.json")))
        json.dump(cfg, open("app_config.json", "w"))
        import manager as m
        got = {k: m.state.get(k) for k in ("oai_key", "metasrc_discogs_token", "oai_endpoint")}
        m.save_config()
        print("RESULT " + json.dumps({"got": got, "file": json.load(open("app_config.json"))}))
    """
    work = tmp_path / "w"
    work.mkdir()
    extra = work / "extra.json"
    extra.write_text(json.dumps({"oai_key": " sk-1 ", "metasrc_discogs_token": None, "oai_endpoint": "http://x/v1"}))
    one = run_app(script, work)
    if one["got"]["oai_key"] is None:
        pytest.skip("vlm module off")
    assert one["got"]["oai_key"] == "sk-1" and one["got"]["oai_endpoint"] == "http://x/v1"
    assert one["got"]["metasrc_discogs_token"] in ("", None)
    sealed = one["file"]["oai_key"]
    assert common.is_sealed(sealed) and one["file"]["oai_endpoint"] == "http://x/v1"
    extra.write_text(json.dumps({"oai_key": sealed}))
    os.rename(work / "secret.key", work / "kept")
    two = run_app(script, work)
    assert two["got"]["oai_key"] == "" and two["file"]["oai_key"] == sealed
    os.replace(work / "kept", work / "secret.key")
    assert run_app(script, work)["got"]["oai_key"] == "sk-1"
