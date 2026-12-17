"""! @file
@brief Actions module: the list (registered actions, presets of a kind, the older
register_ai_actions), the button specs the front ends run, favorites (the admin's, a
user's own, reset), the run route on a file and on a selection, `requires`, the image
tools (a new version, a copy, orientation kept), the takeover of the vision LLM's old
list and the routes kept for API clients."""
import os
import shutil

import numpy as np
import pytest
from PIL import Image

from cimtest import post_json
from modules.actions import module as am, tools

FOLDER = "actions_test"


@pytest.fixture(autouse=True)
def _on(host):
    if host.get_service("actions") is None:
        pytest.skip("actions module off")


@pytest.fixture
def png(app, host):
    """! @brief An indexed PNG of four color bands: (rel, abs path)."""
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)
    rel = f"{FOLDER}/bands.png"
    fp = os.path.join(app.MEDIA_DIR, rel)
    a = np.zeros((24, 32, 3), np.uint8)
    for i, c in enumerate([(250, 20, 20), (20, 240, 30), (30, 40, 230), (200, 200, 60)]):
        a[:, i * 8:(i + 1) * 8] = c
    a[:, :, 1] = np.clip(a[:, :, 1].astype(int) + np.arange(32)[None, :] * 3, 0, 255)   # a gradient too
    Image.fromarray(a).save(fp, "PNG")
    host.core.index_file(rel, force=True)
    yield rel, fp
    for name in os.listdir(os.path.join(app.MEDIA_DIR, FOLDER)):
        app._purge_file_everywhere(f"{FOLDER}/{name}")
    shutil.rmtree(os.path.join(app.MEDIA_DIR, FOLDER), ignore_errors=True)


@pytest.fixture
def action(host):
    """! @brief Register test actions for one test: register(uid, **kw) -> id."""
    made = []

    def register(uid, label="Test action", **kw):
        kw.setdefault("group", "describe")
        aid = host.register_action(uid, label, **kw)
        made.append(aid)
        return aid
    yield register
    for aid in made:
        host.actions.pop(aid, None)


def _listing(client):
    j = client.get("/api/actions").get_json()
    assert j["success"], j
    return j, {a["id"]: a for a in j["actions"]}


def test_listing_has_the_core_detector_and_the_tool_presets(client, ungated):
    """! @brief (ungated: an action whose feature this machine can't run is not offered.)"""
    j, acts = _listing(client)
    det = acts["core.detect"]
    assert det["group"] == "boxes"
    assert det["file"]["url"] == "/api/actions/run" and det["file"]["body"] == {"action": "core.detect"}
    assert det["file"]["needs"] == "file" and det["selection"]["needs"] == "selection"
    tools_ = [a for a in j["actions"] if a["group"] == "image" and a["id"].startswith("preset.")]
    assert {"Posterize (4 levels)", "Sepia", "Black & white"} <= {a["label"] for a in tools_}
    # groups in the fixed order, each listed once
    ids = [g["id"] for g in j["groups"]]
    assert len(ids) == len(set(ids)) and ids.index("boxes") < ids.index("image")


def test_requires_hides_an_action_whose_service_is_missing(client, action):
    action("needs_x", file_fn=lambda *a: {}, requires=("no_such_service",))
    _, acts = _listing(client)
    assert "core.needs_x" not in acts
    action("needs_nothing", file_fn=lambda *a: {})
    _, acts = _listing(client)
    assert "core.needs_nothing" in acts


def test_register_action_checks_its_arguments(host, action):
    with pytest.raises(ValueError):
        host.register_action("bad", "x", group="g")                       # nothing runs it
    with pytest.raises(ValueError):
        host.register_action("bad2", "x", group="g", file_fn=lambda *a: {}, on_done="explode")
    action("dup", file_fn=lambda *a: {})
    with pytest.raises(ValueError):
        host.register_action("dup", "x", group="g", file_fn=lambda *a: {})


def test_single_run_returns_the_result_and_a_selection_writes_it(client, host, png, action):
    rel, fp = png
    seen = []

    def fn(f, bgr, meta, params):
        seen.append((os.path.basename(f), bgr.shape))
        return {"description": "described by the test", "note": "ok"}
    aid = action("describe_test", file_fn=fn)
    j = post_json(client, "/api/actions/run", {"action": aid, "filename": rel})
    assert j["success"] and j["description"] == "described by the test" and j["note"] == "ok"
    assert seen == [("bands.png", (24, 32, 3))]
    # nothing written for the open file: the editor applies it
    assert "described by the test" not in (host.get_service("metadata").description.read(fp) or "")
    j = post_json(client, "/api/actions/run", {"action": aid, "filenames": [rel, f"{FOLDER}/missing.png"]})
    assert j["success"] and j["done"] == 1 and len(j["errors"]) == 1, j
    assert "described by the test" in host.get_service("metadata").description.read(fp)


def test_handlers_and_unknown_actions(client, png, action):
    rel, _ = png
    aid = action("handled", run=lambda body: {"success": True, "message": "single " + body["filename"]},
                 bulk=lambda body: {"success": True, "message": "bulk %d" % len(body["filenames"])})
    assert post_json(client, "/api/actions/run", {"action": aid, "filename": rel})["message"] == "single " + rel
    assert post_json(client, "/api/actions/run", {"action": aid, "filenames": [rel, rel]})["message"] == "bulk 2"
    j = post_json(client, "/api/actions/run", {"action": "core.nope", "filename": rel})
    assert j["success"] is False and j["error"] == am.tr("msg.unknown")
    # a selection-only action is not offered on the open file, nor the other way round
    only = action("only_bulk", bulk=lambda body: {"success": True}, single=False)
    _, acts = _listing(client)
    assert acts[only]["file"] is None and acts[only]["selection"]["needs"] == "selection"


def test_a_dialog_action_is_a_web_call(client, action):
    aid = action("dialog", web_call="openThing()", bulk_web_call="openThing('selection')", desktop="thing_dialog")
    _, acts = _listing(client)
    b = acts[aid]["file"]
    assert b["web_call"] == "openThing()" and b["opens"] == "thing_dialog" and not b.get("url")
    assert acts[aid]["selection"]["web_call"] == "openThing('selection')"


def test_favorites_admin_then_own_then_reset(client, host, action, ungated):
    aid = action("fav_test", file_fn=lambda *a: {})
    am._ensure()
    # the core suggests detect and startup offered it (other tests may have edited the list since)
    assert "core.detect" in host.config.get("actions_fav_offered")
    host.set_config("actions_favorites", [{"action": "core.detect"}], save=False)
    post_json(client, "/api/user/settings", {"actions_favorites": None})
    j, _ = _listing(client)
    assert j["starred"] == ["core.detect"] and j["own"] is False   # the admin's list
    mine = ["core.fav_test"]
    r = post_json(client, "/api/user/settings", {"actions_favorites": mine})
    assert r["success"], r
    j, acts = _listing(client)
    assert j["starred"] == mine and acts[aid]["starred"] and not acts["core.detect"]["starred"]
    assert j["own"] is True
    assert post_json(client, "/api/user/settings", {"actions_favorites": None})["success"]
    j, _ = _listing(client)
    assert j["starred"] == [i for i in am.admin_favorites() if i in {a["id"] for a in j["actions"]}]


def test_older_api_actions_are_offered(client, host, png):
    rel, _ = png
    host.register_ai_actions("oldsrc", lambda: [{"id": "a", "label": "Old style", "target": "regions"}],
                             lambda aid, fp, bgr, meta: {"regions": [], "note": "old ran " + aid})
    try:
        _, acts = _listing(client)
        assert acts["legacy.oldsrc.a"]["group"] == "boxes"
        j = post_json(client, "/api/actions/run", {"action": "legacy.oldsrc.a", "filename": rel})
        assert j["note"] == "old ran a"
    finally:
        host.ai_action_groups[:] = [g for g in host.ai_action_groups if g["source"] != "oldsrc"]


def _preset(host, name):
    return next(p for p in host.config["actions_presets"] if p["name"] == name)


def test_posterize_saves_a_new_version(client, host, png):
    if host.get_service("revisions") is None:
        pytest.skip("revisions module off")
    rel, fp = png
    before = np.asarray(Image.open(fp).convert("RGB")).copy()
    pid = _preset(host, "Posterize (4 levels)")["id"]
    j = post_json(client, "/api/actions/run", {"action": "preset." + pid, "filename": rel})
    assert j["success"], j
    after = np.asarray(Image.open(fp).convert("RGB"))
    assert after.shape == before.shape and not np.array_equal(after, before)
    assert all(np.unique(after[:, :, c]).size <= 4 for c in range(3))
    versions = client.get("/api/revisions", query_string={"path": rel}).get_json()["versions"]
    assert [v["comment"] for v in versions][:2] == ["Posterize (4 levels)", "original"]


def test_a_tool_can_save_a_copy_and_keeps_the_orientation(client, host, app, png, monkeypatch):
    rel, fp = png
    monkeypatch.setitem(host.config, "actions_tool_output", "copy")
    # a JPEG turned by its EXIF: the result is written in the stored frame, same turn
    jrel = f"{FOLDER}/turned.jpg"
    jfp = os.path.join(app.MEDIA_DIR, jrel)
    im = Image.fromarray(np.asarray(Image.open(fp).convert("RGB")))
    exif = Image.Exif()
    exif[0x0112] = 6
    im.save(jfp, "JPEG", exif=exif.tobytes(), quality=95)
    host.core.index_file(jrel, force=True)
    pid = _preset(host, "Black & white")["id"]
    j = post_json(client, "/api/actions/run", {"action": "preset." + pid, "filename": jrel})
    assert j["success"], j
    copies = [n for n in os.listdir(os.path.join(app.MEDIA_DIR, FOLDER)) if n.startswith("turned_black")]
    assert copies, os.listdir(os.path.join(app.MEDIA_DIR, FOLDER))
    out = Image.open(os.path.join(app.MEDIA_DIR, FOLDER, copies[0]))
    assert out.size == im.size and out.getexif().get(0x0112) == 6
    a = np.asarray(out.convert("RGB")).astype(int)
    assert np.abs(a[:, :, 0] - a[:, :, 1]).max() <= 3, "black & white"
    # the original is untouched
    assert np.asarray(Image.open(jfp).convert("RGB")).std(axis=2).max() > 20


def test_tools_refuse_what_they_cannot_change(host, app):
    w = tools.Writer(host, am.tr)
    assert w.check(os.path.join(app.MEDIA_DIR, "x.mp4"))
    assert w.check(os.path.join(app.MEDIA_DIR, "x.svg"))
    assert w.check(os.path.join(app.MEDIA_DIR, "x.png")) is None


def test_the_old_prompt_list_is_taken_over_once(host, monkeypatch):
    cfg = host.config
    monkeypatch.setitem(cfg, "actions_presets", None)
    monkeypatch.setitem(cfg, "actions_offered", [])
    monkeypatch.setitem(cfg, "oai_actions", [{"id": "9", "name": "Mine", "prompt": "say hi", "target": "flag"}])
    monkeypatch.setitem(cfg, "oai_actions_offered", ["6"])
    monkeypatch.setattr(host, "save_config", lambda: None)
    am._startup()
    got = {p["id"]: p for p in cfg["actions_presets"]}
    assert got["9"] == {"id": "9", "name": "Mine", "kind": "prompt", "option": "flag", "value": "say hi"}
    # the vision LLM's defaults were offered before: not added again
    assert not any(p["kind"] == "prompt" and p["id"] != "9" for p in cfg["actions_presets"])
    # the image tools were never offered: they are
    assert any(p["kind"] == "posterize" for p in cfg["actions_presets"])
    # a second start adds nothing; a deleted default stays deleted
    cfg["actions_presets"] = [p for p in cfg["actions_presets"] if p["name"] != "Sepia"]
    n = len(cfg["actions_presets"])
    am._startup()
    assert len(cfg["actions_presets"]) == n


def test_presets_are_cleaned(host):
    rows = am._clean_presets([{"name": "a", "kind": "color", "option": "sepia", "value": 50},
                              {"name": "no kind"}, {"id": "x", "name": "b", "kind": "posterize"},
                              {"id": "x", "name": "c", "kind": "posterize"}])
    assert [r["name"] for r in rows] == ["a", "b", "c"]
    assert len({r["id"] for r in rows}) == 3 and rows[0]["value"] == "50"


def test_old_routes_answer(client, host, png, ungated):
    rel, _ = png
    j = client.get("/api/ai/actions").get_json()
    assert j["success"] and any(a["id"] == "core.detect" for g in j["groups"] for a in g["actions"])
    if host.action_kinds.get("prompt") and host.get_service("llm"):
        prompts = client.get("/api/ai_actions").get_json()["actions"]
        assert prompts and {"id", "name", "prompt", "target"} <= set(prompts[0])
    j = post_json(client, "/api/bulk_llm", {"action_id": "no-such", "filenames": [rel]})
    assert j["success"] is False
