"""! @file
@brief Install mode and the module map (ultralight starts every plugin off, switching
modes keeps the choices), failed module installs (not retried at every start, kept for
the admins), the installer's first administrator and the docker settings path."""
import json
import os
import sqlite3
import subprocess
import sys

from flask import Flask
from werkzeug.security import check_password_hash

import install_mode
from modules import loader
from modules.auth import auth as auth_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# -- install_mode -------------------------------------------------------------------------
def test_entering_ultralight_sets_the_full_choices_aside_and_leaving_restores_them():
    cfg = {"install": {"mode": "cpu"}, "modules": {"faces": True, "books": False}}
    assert install_mode.apply_mode(cfg, "ultralight")
    assert cfg["modules"] == {} and cfg["install"]["mode"] == "ultralight"
    assert not install_mode.apply_mode(cfg, "ultralight")              # nothing more to do
    cfg["modules"]["books"] = True                                      # chosen under ultralight
    assert install_mode.apply_mode(cfg, "cuda")
    assert cfg["modules"] == {"faces": True, "books": True} and "modules_full" not in cfg["install"]


def test_an_older_ultralight_config_is_reset_once():
    """! @brief Before this change ultralight saved every module on: reset that map once."""
    cfg = {"install": {"mode": "ultralight"}, "modules": {"faces": True}}
    assert install_mode.apply_mode(cfg, "ultralight") and cfg["modules"] == {}
    cfg["modules"]["faces"] = True
    assert not install_mode.apply_mode(cfg, "ultralight") and cfg["modules"] == {"faces": True}


def test_environment_names_the_mode_and_the_settings_file(monkeypatch, tmp_path):
    monkeypatch.setenv("CIM_INSTALL_MODE", "ultralight")
    assert install_mode.current_mode({"install": {"mode": "cpu"}}) == "ultralight"
    path = tmp_path / "data" / "app_config.json"
    monkeypatch.setenv("CIM_CONFIG", str(path))
    assert install_mode.config_path() == str(path)
    install_mode.save({"a": 1})
    assert install_mode.load() == {"a": 1}


# -- loader: enable state -----------------------------------------------------------------
def _reg(*ids, **manifest):
    reg = loader.ModuleRegistry()
    for mid in ids:
        m = {"id": mid, "name": mid, "requires": [], "after": [], "pip": [], "pip_optional": [], **manifest}
        reg._plugins[mid] = loader.LoadedModule(m, None, "/nowhere")
    return reg


def test_ultralight_defaults_every_plugin_off_and_saves_only_choices():
    reg = _reg("a", "b", "c")
    reg.init_state({"b": True}, "ultralight")
    assert [reg.is_enabled(m) for m in "abc"] == [False, True, False]
    reg.init_state({"b": False}, "cpu")
    assert [reg.is_enabled(m) for m in "abc"] == [True, False, True]
    reg.set_enabled("c", False)
    saved = reg.saved_state()
    assert saved.get("b") is False and saved.get("c") is False and "a" not in saved


# -- loader: failed installs --------------------------------------------------------------
def _setup_failures(monkeypatch, tmp_path, installable=()):
    """! @brief A fake pip that installs only `installable`; returns the list of pip calls."""
    calls, placed = [], set()
    monkeypatch.setattr(loader, "FAILED_FILE", str(tmp_path / "logs" / "failed.json"))
    monkeypatch.setattr(loader, "_dep_installed", lambda d: loader._split_dep(d)[0] in placed)

    def pip(pkgs, logger):
        calls.append(list(pkgs))
        ok = all(p in installable for p in pkgs)
        if ok:
            placed.update(pkgs)
        return ok
    monkeypatch.setattr(loader, "_pip", pip)
    cfg = tmp_path / "app_config.json"
    cfg.write_text(json.dumps({"modules": {}}))
    return calls, str(cfg)


def test_a_failed_install_is_not_retried_at_every_start(monkeypatch, tmp_path):
    calls, cfg = _setup_failures(monkeypatch, tmp_path)
    reg = _reg("m", pip=["no-wheel-here"])
    reg.install_all_deps(cfg)
    reg.install_all_deps(cfg)
    assert calls == [["no-wheel-here"]]                                 # second start: left alone
    fails = reg.install_failures()
    assert [f["package"] for f in fails] == ["no-wheel-here"] and fails[0]["modules"] == ["m"]
    reg.install_all_deps(cfg, retry=True)                              # module_deps.py --retry
    reg.install_deps("m")                                               # enabling it again
    assert len(calls) == 3


def test_an_update_or_a_new_spec_tries_again(monkeypatch, tmp_path):
    calls, cfg = _setup_failures(monkeypatch, tmp_path)
    reg = _reg("m", pip=["no-wheel-here"])
    reg.install_all_deps(cfg)
    monkeypatch.setattr(loader, "_app_version", lambda: "99.0")
    reg.install_all_deps(cfg)
    assert len(calls) == 2


def test_a_later_success_clears_the_record(monkeypatch, tmp_path):
    calls, cfg = _setup_failures(monkeypatch, tmp_path, installable={"flaky"})
    reg = _reg("m", pip=["flaky"])
    fails = {}
    loader._note_attempt(fails, "m", ["flaky"])
    loader._write_failures(fails)
    assert reg.install_failures()
    reg.install_deps("m")
    assert reg.install_failures() == [] and loader.read_failures() == {}


def test_core_packages_are_never_recorded(monkeypatch, tmp_path):
    calls, cfg = _setup_failures(monkeypatch, tmp_path)
    reg = _reg("m", pip=["torch:no_such_torch_q"])
    reg.install_all_deps(cfg)
    assert calls == [] and reg.install_failures() == []


def test_ultralight_installs_nothing_for_modules_nobody_enabled(monkeypatch, tmp_path):
    calls, cfg = _setup_failures(monkeypatch, tmp_path)
    monkeypatch.setenv("CIM_INSTALL_MODE", "ultralight")
    reg = _reg("m", pip=["something"])
    reg.install_all_deps(cfg)
    assert calls == []


def test_admins_are_told_once_per_failure(app, client, monkeypatch, tmp_path):
    monkeypatch.setattr(loader, "FAILED_FILE", str(tmp_path / "failed.json"))
    monkeypatch.setattr(app, "INSTALL_ALERTS_SEEN", str(tmp_path / "seen.json"))
    loader._write_failures({"x": {"spec": "no-such-pkg-alert:no_such_pkg_alert", "label": "no-such-pkg-alert",
                                  "modules": ["faces"], "ts": 1000.0}})
    got = client.get("/api/install_alerts").get_json()
    assert [f["package"] for f in got["failures"]] == ["no-such-pkg-alert"] and "--retry" in got["retry"]
    assert client.post("/api/install_alerts/seen", json={"ts": 1000.0}).status_code == 200
    assert client.get("/api/install_alerts").get_json()["failures"] == []
    loader._write_failures({"x": {"spec": "no-such-pkg-alert:no_such_pkg_alert", "ts": 2000.0}})
    assert len(client.get("/api/install_alerts").get_json()["failures"]) == 1   # failed again


# -- first administrator ------------------------------------------------------------------
def _auth(cfg):
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    saved = []
    a = auth_mod.Auth(Flask("t"), lambda: db, get_cfg=lambda: cfg, save_cfg=lambda: saved.append(dict(cfg)))
    return a, saved


def test_installer_admin_is_created_once_and_forgotten(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CIM_CONFIG", raising=False)
    env = dict(os.environ, CIM_ADMIN_PASSWORD="s3cret-pw", PYTHONPATH=ROOT)
    out = subprocess.run([sys.executable, os.path.join(ROOT, "install_check.py"), "config", "cpu",
                          "--admin", "boss"], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert out.returncode == 0, out.stderr
    cfg = json.loads((tmp_path / "app_config.json").read_text())
    assert cfg["install"]["mode"] == "cpu" and "s3cret-pw" not in json.dumps(cfg)
    auth_cfg = cfg["auth"]
    a, saved = _auth(auth_cfg)
    u = a.get_user("boss")
    assert u and u["is_admin"] and check_password_hash(u["password_hash"], "s3cret-pw")
    assert "bootstrap" not in auth_cfg and saved


def test_installer_without_admin_warns_on_a_fresh_install(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CIM_CONFIG", raising=False)
    run = lambda: subprocess.run([sys.executable, os.path.join(ROOT, "install_check.py"), "config", "cpu"],
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert "--admin" in run().stdout
    assert "--admin" not in run().stdout                                # an update: said already


def test_environment_admin_and_existing_accounts(monkeypatch):
    monkeypatch.setenv("CIM_ADMIN_USER", "dock")
    monkeypatch.setenv("CIM_ADMIN_PASSWORD", "pw-dock-1")
    a, _ = _auth({})
    assert a.get_user("dock")["is_admin"]
    # a second start (or a changed password in the environment) never adds or resets one
    monkeypatch.setenv("CIM_ADMIN_USER", "other")
    assert a.bootstrap_admin() is None and a.get_user("other") is None