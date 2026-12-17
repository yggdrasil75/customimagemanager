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


def test_prompt_kind_registered(host):
    """! @brief The prompt presets are the actions module's; this module gives the kind:
    it needs the llm service, its option is the target and its group follows it."""
    k = host.action_kinds["prompt"]
    assert k["requires"] == ("llm",) and k["feature"] == "ai.llm"
    assert {"description", "tags", "regions", "flag"} <= {o[0] for o in k["options"]()}
    assert k["group"]({"option": "regions"}) == "boxes" and k["group"]({"option": "tags"}) == "tags"
    assert [d["id"] for d in k["defaults"]] == [a["id"] for a in actions.DEFAULT_ACTIONS]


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


@pytest.fixture
def configured(host, monkeypatch):
    monkeypatch.setitem(host.config, "oai_endpoint", "http://llm.test")
    monkeypatch.setitem(host.config, "oai_model", "m")


def _preset_action(host, group):
    """! @brief The id of a prompt preset in `group`, from the actions module's list."""
    return next(a["id"] for a in host.get_service("actions")["list"]("write")
                if a.get("kind") == "prompt" and a["group"] == group)


def _params(target, prompt="please"):
    return {"option": target, "value": prompt, "name": "t"}


def test_unconfigured_prompt_says_so(host, jpeg, monkeypatch):
    monkeypatch.setitem(host.config, "oai_model", "")
    res = actions.run_prompt(jpeg[1], None, None, _params("description"))
    assert res["success"] is False and res["error"] == actions.tr("msg.not_configured")


def test_tags_prompt_goes_through_tagging(host, client, jpeg, configured, monkeypatch):
    """! @brief On the open file the tags come back for the editor (tagging.js adds them as
    the user); on a selection the actions module writes them as suggestions."""
    tg = host.get_service("tagging")
    if tg is None or host.get_service("actions") is None:
        pytest.skip("tagging or actions module off")
    rel, fp = jpeg
    monkeypatch.setattr(actions.client, "call", lambda *a, **k: ["cat", "red hair"])
    assert actions.run_prompt(fp, None, None, _params("tags")) == {"tags": ["cat", "red hair"]}
    assert tg.get(rel) == []
    aid = _preset_action(host, "tags")
    j = post_json(client, "/api/actions/run", {"action": aid, "filenames": [rel]})
    assert j["success"] and j.get("done") == 1, j
    assert tg.get(rel) == [{"tag": "general:cat", "confirmed": False},
                           {"tag": "general:red hair", "confirmed": False}]


def test_tags_prompt_without_tagging_asks_nothing(host, jpeg, configured, monkeypatch):
    rel, fp = jpeg
    asked = []
    monkeypatch.setattr(actions.client, "call", lambda *a, **k: asked.append(a) or ["cat"])
    real = host.get_service
    monkeypatch.setattr(host, "get_service", lambda n, d=None: None if n == "tagging" else real(n, d))
    res = actions.run_prompt(fp, None, None, _params("tags"))
    assert res["tags"] == [] and not asked


def test_regions_prompt_goes_through_boxes(host, client, jpeg, configured, monkeypatch):
    """! @brief The "regions" target: on the open file the model's boxes come back
    unconfirmed (their class names added); on a selection the actions module adds them
    (one over an existing region fills it); with the boxes module off: none, with a note."""
    bx = host.get_service("boxes")
    if bx is None or host.get_service("actions") is None:
        pytest.skip("boxes or actions module off")
    rel, _ = jpeg
    fp = host.safe_path(host.media_dir, rel)
    bx.set(rel, [{"class_name": "cat", "cx": .3, "cy": .3, "w": .2, "h": .2, "confirmed": True}])
    monkeypatch.setattr(actions.client, "call", lambda *a, **k: [
        {"class_name": "object", "cx": .31, "cy": .3, "w": .2, "h": .2},
        {"class_name": "vlm_t_lamp", "cx": .8, "cy": .8, "w": .1, "h": .1}])
    added = []
    monkeypatch.setattr(bx, "add_classes", lambda names: added.extend(names))
    got = actions.run_prompt(fp, None, None, _params("regions"))["regions"]
    assert [(r["class_name"], r["confirmed"]) for r in got] == [("object", False), ("vlm_t_lamp", False)]
    assert "vlm_t_lamp" in added
    aid = _preset_action(host, "boxes")
    j = post_json(client, "/api/actions/run", {"action": aid, "filenames": [rel]})
    assert j["success"] and j.get("done") == 1, j
    assert [(r["class_name"], r["confirmed"]) for r in bx.get(rel)] == [("cat", True), ("vlm_t_lamp", False)]
    monkeypatch.delitem(host.services, "boxes")
    assert actions.run_prompt(fp, None, None, _params("regions")) == {"regions": [], "note": actions.tr("msg.boxes_off")}
