"""! @file
@brief transport: the plain-HTTP policy (allow / private / local, extra local networks,
the exempt sealed paths), trusted proxies (believed from them, stripped from anyone
else), HSTS, the public policy route and the admin lock-out guard.
"""

import ipaddress

import pytest

from modules.transport import module as tm

LAN, NET, TAILNET, LOOP = "192.168.1.5", "203.0.113.5", "100.100.1.1", "127.0.0.1"


@pytest.fixture
def policy(host):
    """! @brief set(policy=..., networks=..., proxies=..., hsts=...) for one test, restored after."""
    keys = {"policy": tm.POLICY_KEY, "networks": tm.NETS_KEY, "proxies": tm.PROXIES_KEY, "hsts": tm.HSTS_KEY}
    old = {k: host.config.get(k, tm.DEFAULTS[k]) for k in keys.values()}

    def set_(**kw):
        for name, v in kw.items():
            host.set_config(keys[name], v, save=False)
    yield set_
    for k, v in old.items():
        host.config[k] = v


def get(client, path, addr, headers=None, scheme="http"):
    return client.get(path, headers=headers or {}, base_url=scheme + "://cim.test",
                      environ_base={"REMOTE_ADDR": addr})


def refused(r):
    return r.status_code == 403 and (not r.is_json or r.get_json().get("transport") == "refused")


def test_settings_live_in_their_own_admin_tab_and_the_module_can_be_switched_off(app, host):
    fields = [f for f in host.settings_fields if f["module_id"] == "transport"]
    assert {f["key"] for f in fields} == {tm.POLICY_KEY, tm.NETS_KEY, tm.PROXIES_KEY, tm.HSTS_KEY}
    assert {f["pane"] for f in fields} == {tm.TAB}
    tab = [t for t in host.settings_tabs if t["id"] == tm.TAB][0]
    assert tab["admin_only"] and tab["group"] == "admin"
    assert app.module_registry.is_core("transport") is False


def test_allow_is_the_default_and_serves_everyone(client, host):
    assert host.config.get(tm.POLICY_KEY) == "allow"
    assert get(client, "/api/auth/config", NET).status_code == 200
    j = get(client, "/api/transport/pub/policy", NET).get_json()
    assert j == {"ok": True, "policy": "allow", "secure": False, "local": True, "accepted": True}


def test_local_refuses_other_machines_but_not_this_one(client, policy):
    policy(policy="local")
    for addr in (LAN, NET, "::ffff:192.168.1.5", "fe80::1"):
        r = get(client, "/api/list", addr)
        assert refused(r) and r.get_json()["transport"] == "refused", addr
    page = get(client, "/login", LAN, headers={"Accept": "text/html"})
    assert page.status_code == 403 and b"secure connection" in page.data
    assert b'type="password"' not in page.data, "a refused browser never gets the sign-in form"
    assert get(client, "/api/auth/config", LOOP).status_code == 200
    assert get(client, "/api/auth/config", "::1").status_code == 200


def test_https_is_always_served(client, policy):
    policy(policy="local")
    assert get(client, "/api/auth/config", NET, scheme="https").status_code == 200


def test_private_serves_the_home_network_and_refuses_the_internet(client, policy):
    policy(policy="private")
    assert get(client, "/api/auth/config", LAN).status_code == 200
    assert get(client, "/api/auth/config", "fe80::1").status_code == 200
    assert refused(get(client, "/api/auth/config", NET))


def test_networks_treated_as_local(client, policy):
    policy(policy="local", networks="100.64.0.0/10")
    assert get(client, "/api/auth/config", TAILNET).status_code == 200
    assert refused(get(client, "/api/auth/config", LAN))


def test_modules_declare_their_exempt_paths(client, host, policy):
    """! @brief family_share (sealed inbound API) and remote_access (public client config) exempt
    their own paths through the service; nothing else is."""
    policy(policy="local")
    svc = host.get_service("transport")
    with pytest.raises(ValueError):
        svc["exempt"]("/static/")
    assert refused(get(client, "/api/family_share/state", NET)), "the rest of a module is not exempt"
    for path in ("/api/family_share/inbound/ping", "/api/remote_access/pub/client"):
        r = get(client, path, NET)
        assert not refused(r), path
    j = get(client, "/api/transport/pub/policy", NET).get_json()
    assert j["accepted"] is False and j["policy"] == "local" and j["local"] is False
    assert "client" not in j and NET not in str(j), "the policy answer carries no address"


def test_a_trusted_proxy_is_believed(client, policy):
    policy(policy="local")
    # the proxy on this machine forwards a public client over plain HTTP: refused
    assert refused(get(client, "/api/auth/config", LOOP, {"X-Forwarded-For": NET}))
    # ... and over HTTPS: served, with HSTS
    r = get(client, "/api/auth/config", LOOP, {"X-Forwarded-For": NET, "X-Forwarded-Proto": "https"})
    assert r.status_code == 200 and r.headers.get("Strict-Transport-Security") == tm.HSTS_VALUE
    # entries left of the proxy's own are the client's word: the right-most untrusted one counts
    assert refused(get(client, "/api/auth/config", LOOP, {"X-Forwarded-For": LOOP + ", " + NET}))


def test_anyone_else_cannot_claim_https_or_a_local_address(client, policy):
    policy(policy="local")
    spoof = {"X-Forwarded-For": LOOP, "X-Forwarded-Proto": "https", "X-Real-IP": LOOP, "Forwarded": "for=127.0.0.1"}
    r = get(client, "/api/auth/config", NET, spoof)
    assert refused(r) and "Strict-Transport-Security" not in r.headers


def test_no_trusted_proxies_believes_none(client, policy):
    policy(policy="local", proxies="")
    r = get(client, "/api/auth/config", LOOP, {"X-Forwarded-For": NET})
    assert r.status_code == 200, "the proxy's own (loopback) address counts when it isn't trusted"


def test_hsts_only_on_https_and_can_be_turned_off(client, policy):
    assert "Strict-Transport-Security" not in get(client, "/api/auth/config", LOOP).headers
    assert get(client, "/api/auth/config", LOOP, scheme="https").headers["Strict-Transport-Security"] == tm.HSTS_VALUE
    policy(hsts=False)
    assert "Strict-Transport-Security" not in get(client, "/api/auth/config", LOOP, scheme="https").headers


def test_settings_validate(host, policy):
    with pytest.raises(ValueError):
        host.set_config(tm.POLICY_KEY, "sometimes", save=False)
    with pytest.raises(ValueError):
        host.set_config(tm.NETS_KEY, "10.0.0.0/8, not-a-net", save=False)
    policy(networks="10.8.0.0/24 100.64.0.0/10,::1")
    assert host.config[tm.NETS_KEY] == "10.8.0.0/24, 100.64.0.0/10, ::1"


def test_an_admin_cannot_lock_out_their_own_connection(app, host, policy):
    flask_app = app.app
    with flask_app.test_request_context("/api/update_settings", method="POST",
                                        environ_base={"REMOTE_ADDR": LAN}):
        with pytest.raises(ValueError, match="your own connection"):
            host.set_config(tm.POLICY_KEY, "local", save=False)
        host.set_config(tm.POLICY_KEY, "private", save=False)     # LAN stays allowed: fine
    with flask_app.test_request_context("/api/update_settings", method="POST", base_url="https://cim.test",
                                        environ_base={"REMOTE_ADDR": NET}):
        host.set_config(tm.POLICY_KEY, "local", save=False)       # over HTTPS: fine


@pytest.mark.parametrize("raw,want", [
    ("https://10.0.0.9", "10.0.0.9"), ("http://10.0.0.9:8080/cim/", "10.0.0.9"),
    ("10.0.0.9:443", "10.0.0.9"), ("[fd00::9]:443", "fd00::9"), ("https://[::1]/", "::1"),
    ("172.16.0.0/12", "172.16.0.0/12"), ("localhost", "localhost"),
    ("https://LOCALHOST:8443/x", "localhost"), ("10.0.0.9 10.0.0.9", "10.0.0.9")])
def test_trusted_proxies_take_urls_and_host_names(host, policy, raw, want):
    """! @brief What people paste into Trusted proxies: a URL, host:port, a name. Addresses are
    normalised; a name is kept as a name (re-resolved while running)."""
    policy(proxies=raw)
    assert host.config[tm.PROXIES_KEY] == want


def test_trusted_proxies_reject_what_cannot_be_used(host, policy):
    for bad in ("no-such-host.invalid", "https://no-such-host.invalid/", "bad host!"):
        with pytest.raises(ValueError):
            host.set_config(tm.PROXIES_KEY, bad, save=False)


def test_a_proxy_named_by_host_is_believed(client, policy, monkeypatch):
    """! @brief A proxy listed by name (a Docker service) is trusted at its resolved address,
    and a name that stops resolving is skipped without dropping the rest of the list."""
    PROXY = "172.18.0.7"
    real = tm._resolve
    monkeypatch.setattr(tm, "_resolve", lambda h: [ipaddress.ip_network(PROXY)] if h == "nginx" else real(h))
    policy(policy="local", proxies="nginx")
    r = get(client, "/api/auth/config", PROXY, {"X-Forwarded-For": NET, "X-Forwarded-Proto": "https"})
    assert r.status_code == 200 and r.headers.get("Strict-Transport-Security") == tm.HSTS_VALUE
    nets = tm.parse_networks("nginx, gone.invalid, 10.0.0.1", on_error=lambda m: None)
    assert [str(n) for n in nets] == [PROXY + "/32", "10.0.0.1/32"]


@pytest.mark.parametrize("raw,want", [
    ("::ffff:10.0.0.1", "10.0.0.1"), ("[::1]", "::1"), ("fe80::1%eth0", "fe80::1"), ("nope", None)])
def test_parse_ip(raw, want):
    ip = tm.parse_ip(raw)
    assert (str(ip) if ip else None) == want


def test_this_machines_own_addresses_are_local(client, policy, monkeypatch):
    """! @brief A request from one of the server's own addresses never crossed a network
    (the link delivering to a LAN-address target, a proxy on this host bound to it)."""
    monkeypatch.setattr(tm, "own_addresses", lambda: frozenset({ipaddress.ip_address(LAN)}))
    policy(policy="local")
    assert get(client, "/api/auth/config", LAN).status_code == 200
    assert refused(get(client, "/api/auth/config", "192.168.1.6"))


def test_protected_is_https_this_machine_or_a_local_network(app, host, policy):
    """! @brief protected() is independent of the plain-HTTP policy: what a step that must not be
    tampered with (confirming check words) asks."""
    svc = host.get_service("transport")
    policy(policy="allow", networks="100.64.0.0/10")
    cases = [(LOOP, "http", True), (LAN, "http", False), (NET, "https", True), (TAILNET, "http", True)]
    for addr, scheme, want in cases:
        with app.app.test_request_context("/", base_url=scheme + "://cim.test", environ_base={"REMOTE_ADDR": addr}):
            assert svc["protected"]() is want, (addr, scheme)