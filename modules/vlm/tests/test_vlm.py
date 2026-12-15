"""! @file
@brief Vision-LLM module: routes and provider wiring. Calls to the endpoint only
happen with --cim-remote (and --cim-config pointing at a config with the
endpoint + model)."""
import os
import shutil

import pytest
from PIL import Image

import cimtest
from cimtest import post_json
from modules.vlm import actions

FOLDER = "vlm_tags_test"


def test_actions_route(client, ungated):
    j = client.get("/api/ai_actions").get_json()
    assert j["success"] and isinstance(j["actions"], list)


def test_providers_are_prompted_where_expected(app):
    b = app.module_host.broker
    det = b._providers["detect"].get("vlm")
    assert det is not None and det.prompted, "vlm detect needs a prompt; must be foreground-only"
    for cap in ("classify", "tag", "describe", "ocr", "iqa"):
        p = b._providers.get(cap, {}).get("vlm")
        assert p is not None, f"vlm should provide {cap}"
        assert p.resource, f"vlm {cap} must declare its endpoint resource"


def test_unconfigured_is_unavailable(app, monkeypatch):
    b = app.module_host.broker
    monkeypatch.setitem(app.module_host.config, "oai_model", "")
    assert b._providers["describe"]["vlm"].available() is False
    assert b._providers["describe"]["vlm"].reason()


def test_describe_live(app, upload, client):
    if not cimtest.REMOTE:
        pytest.skip("needs --cim-remote")
    p = app.module_host.broker._providers["describe"]["vlm"]
    if not p.available():
        pytest.skip(f"vlm not configured: {p.reason()} (pass --cim-config)")
    from cimtest import load_image
    out = app.module_host.broker.request("describe", provider="vlm")(load_image("person_single.jpg"))
    assert isinstance(out, str) and out.strip()


@pytest.fixture
def jpeg(app, host):
    """! @brief An indexed JPEG (no upload, so no cjxl needed): (rel, abs path)."""
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)
    rel = f"{FOLDER}/a.jpg"
    fp = os.path.join(app.MEDIA_DIR, rel)
    Image.new("RGB", (16, 12), (90, 10, 10)).save(fp, "JPEG")
    host.core.index_file(rel, force=True)
    yield rel, fp
    app._purge_file_everywhere(rel)
    shutil.rmtree(os.path.join(app.MEDIA_DIR, FOLDER), ignore_errors=True)


def test_tags_action_goes_through_tagging(host, jpeg, monkeypatch):
    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    rel, fp = jpeg
    monkeypatch.setitem(host.get_service("llm"), "call", lambda *a, **k: ["cat", "red hair"])
    monkeypatch.setattr(actions.client, "call", lambda *a, **k: ["cat", "red hair"])
    act = {"target": "tags", "prompt": "tags please"}
    # the editor's picker only hands the tags back (tagging.js adds them as the user)
    assert actions.run_one(act, fp, None) == {"tags": ["cat", "red hair"]}
    assert tg.get(rel) == []
    # a bulk run writes them as suggestions through the tagging module's action target
    assert actions.apply(fp, act)
    assert tg.get(rel) == [{"tag": "general:cat", "confirmed": False},
                           {"tag": "general:red hair", "confirmed": False}]


def test_tags_action_without_tagging_writes_nothing(host, jpeg, monkeypatch):
    rel, fp = jpeg
    monkeypatch.setattr(actions.client, "call", lambda *a, **k: ["cat"])
    monkeypatch.delitem(host.action_targets, "tags", raising=False)
    real = host.get_service
    monkeypatch.setattr(host, "get_service", lambda n, d=None: None if n == "tagging" else real(n, d))
    act = {"target": "tags", "prompt": "tags please"}
    assert actions.apply(fp, act) is False
    assert actions.run_one(act, fp, None) == {"tags": []}
    assert "cat" not in host.get_service("metadata").description.read(fp)


def test_regions_action_goes_through_boxes(host, jpeg, monkeypatch):
    """! @brief The "regions" target adds the model's boxes through the boxes service (one
    over an existing region fills it) and its class names with add_classes; with the
    boxes module off it writes none and the picker gets none, with a note."""
    bx = host.get_service("boxes")
    if bx is None:
        pytest.skip("boxes module off")
    rel, _ = jpeg
    fp = host.safe_path(host.media_dir, rel)
    bx.set(rel, [{"class_name": "cat", "cx": .3, "cy": .3, "w": .2, "h": .2, "confirmed": True}])
    monkeypatch.setattr(actions.client, "call", lambda *a, **k: [
        {"class_name": "object", "cx": .31, "cy": .3, "w": .2, "h": .2},
        {"class_name": "vlm_t_lamp", "cx": .8, "cy": .8, "w": .1, "h": .1}])
    added = []
    monkeypatch.setattr(bx, "add_classes", lambda names: added.extend(names))
    act = {"target": "regions", "prompt": "boxes please"}
    assert len(actions.apply(fp, act)) == 2
    got = bx.get(rel)
    assert [(r["class_name"], r["confirmed"]) for r in got] == [("cat", True), ("vlm_t_lamp", False)]
    assert "vlm_t_lamp" in added
    assert [r["class_name"] for r in actions.run_one(act, fp, None)["regions"]] == ["object", "vlm_t_lamp"]
    monkeypatch.delitem(host.services, "boxes")
    assert actions.apply(fp, act) == []
    assert actions.run_one(act, fp, None) == {"regions": [], "note": actions.tr("msg.boxes_off")}
    assert [r["class_name"] for r in host.core.read_metadata(fp)["regions"]] == ["cat", "vlm_t_lamp"]
