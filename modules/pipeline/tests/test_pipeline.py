"""! @file
@brief Pipeline module: applying an analysis to a file's metadata; the run's tags go to
the tagging module as suggestions."""
import os
import shutil

import pytest
import requests
from PIL import Image
from cimtest import read_meta, write_meta, box, media_path

from modules.pipeline import engine
from modules.pipeline import pipeline_core as pc

FOLDER = "pipeline_tags_test"


def _analysis(**kw):
    a = {"tags": ["outdoor", "street"], "summary": "a man", "subjects": [
        {"label": "person", "name": "", "box": {"cx": .5, "cy": .55, "w": .4, "h": .8},
         "description": "man in coat", "tags": ["coat"]}]}
    a.update(kw)
    return a


@pytest.fixture
def tagging(host):
    svc = host.get_service("tagging")
    if svc is None:
        pytest.skip("tagging module off")
    return svc


@pytest.fixture
def jpeg(app, host):
    """! @brief make(name) -> rel: a small indexed JPEG (no upload, so no cjxl needed)."""
    made = []
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)

    def make(name):
        rel = f"{FOLDER}/{name}"
        Image.new("RGB", (16, 12), (len(name) * 9 % 255, 10, 10)).save(os.path.join(app.MEDIA_DIR, rel), "JPEG")
        made.append(rel)
        host.core.index_file(rel, force=True)
        return rel
    yield make
    for rel in made:
        app._purge_file_everywhere(rel)
    shutil.rmtree(os.path.join(app.MEDIA_DIR, FOLDER), ignore_errors=True)


def test_apply_adds_tags_as_suggestions(app, tagging, jpeg):
    rel = jpeg("a.jpg")
    tags, desc, _regions = pc._apply_pipeline_result(media_path(rel), _analysis())
    got = tagging.get(rel)
    assert {"tag": "general:outdoor", "confirmed": False} in got
    assert {"tag": "general:street", "confirmed": False} in got, "AI tags land unconfirmed"
    assert tags == got and "a man" in desc
    # the subject's tags stay region tags, not file tags
    assert not any(t["tag"] == "general:coat" for t in got)


def test_a_confirmed_tag_is_not_downgraded_or_duplicated(tagging, jpeg):
    rel = jpeg("b.jpg")
    tagging.set(rel, ["Outdoor"])
    pc._apply_pipeline_result(media_path(rel), _analysis())
    got = [t for t in tagging.get(rel) if t["tag"].lower() == "general:outdoor"]
    assert got == [{"tag": "general:Outdoor", "confirmed": True}]


def test_tags_are_skipped_without_tagging(monkeypatch, tagging, jpeg):
    rel = jpeg("c.jpg")
    monkeypatch.setattr(pc, "_tagging", lambda: None)
    tags, desc, _regions = pc._apply_pipeline_result(media_path(rel), _analysis())
    assert tags == [] and "a man" in desc
    monkeypatch.undo()
    assert tagging.get(rel) == []
    # a user-triggered run without the right to edit tags writes none either
    assert pc._apply_pipeline_result(media_path(rel), _analysis(), None)[0] == []
    assert tagging.get(rel) == []


def test_known_context_names_come_from_tagging(tagging, jpeg):
    rel = jpeg("d.jpg")
    tagging.set(rel, ["character:Ana", "beach", {"tag": "location:pt|lisbon", "confirmed": False}])
    known = pc._known_context(media_path(rel))
    assert set(known["tags"]) == {"Ana", "beach", "lisbon"}
    assert "Ana" in known["names"]
    assert set(pc._metadata_context(media_path(rel))["tags"]) == {"Ana", "beach", "lisbon"}


def test_subject_reuses_existing_person_box(client, upload):
    fn = upload(seed=503)
    write_meta(client, fn, regions=[box(region_name="jill", confirmed=True)])
    pc._apply_pipeline_result(media_path(fn), _analysis())
    persons = [r for r in read_meta(client, fn)["regions"] if r["class_name"] == "person"]
    assert len(persons) == 1, f"{len(persons)} person boxes after the pipeline ran"
    p = persons[0]
    # the hand-made box keeps its name, place and confirmation; the run adds what it lacked
    assert p["region_name"] == "jill" and p["confirmed"] is True and abs(p["cy"] - .5) < 1e-3
    assert p["region_description"] == "man in coat"
    assert [t["tag"] for t in p["region_tags"]] == ["coat"]


def test_running_twice_adds_no_boxes(client, upload):
    fn = upload(seed=505)
    a = _analysis(subjects=_analysis()["subjects"] + [
        {"label": "person", "box": {"cx": .15, "cy": .5, "w": .2, "h": .6}, "tags": [],
         "sub_boxes": [{"class_name": "hat", "cx": .15, "cy": .25, "w": .1, "h": .08}]}])
    pc._apply_pipeline_result(media_path(fn), a)
    n = len(read_meta(client, fn)["regions"])
    assert n == 3
    pc._apply_pipeline_result(media_path(fn), a)
    assert len(read_meta(client, fn)["regions"]) == n


def test_two_people_close_together_stay_two_boxes(client, upload):
    fn = upload(seed=506)
    write_meta(client, fn, regions=[box(cx=.45, w=.4)])
    pc._apply_pipeline_result(media_path(fn), _analysis(subjects=[
        {"label": "person", "box": {"cx": .45, "cy": .5, "w": .4, "h": .8}},
        {"label": "person", "box": {"cx": .5, "cy": .5, "w": .4, "h": .8}}]))
    assert len([r for r in read_meta(client, fn)["regions"] if r["class_name"] == "person"]) == 2


def test_route_requires_llm(client, upload, app, ungated):
    fn = upload(seed=504)
    saved = app.state.get("oai_endpoint")
    app.state["oai_endpoint"] = ""
    try:
        j = client.post("/api/run_pipeline", json={"filename": fn}).get_json()
        assert j["success"] is False and "LLM" in j["error"]
    finally:
        app.state["oai_endpoint"] = saved


def test_comic_panel_model_is_a_models_tab_choice(client, app):
    """The comic panel detector is a model pick (Models -> Comic panels: YOLO weights or
    the built-in contour method), not a free-text path in the module's settings."""
    caps = {c["id"]: c for c in client.get("/api/models").get_json()["capabilities"]}
    assert "detect.panels" in caps
    prov = {p["id"]: p for p in caps["detect.panels"]["providers"]}
    assert {"yolo-panels", "contour"} <= set(prov)
    assert [f["key"] for f in prov["yolo-panels"]["settings"]] == ["panel_model"]
    assert prov["contour"]["available"]
    fields = {f["key"] for f in client.get("/api/modules").get_json()["settings_fields"]}
    assert "panel_model" not in fields
    import numpy as np
    from modules.pipeline import pipeline_core as pc
    assert pc._run_panels(np.zeros((64, 64, 3), np.uint8)) == []      # contour: the callers' own CV path

def test_merging_is_the_boxes_service_and_off_without_it(client, upload, host, tagging, monkeypatch):
    """! @brief The run's boxes are merged by the boxes service (rule "same_kind"; the
    pipeline has no overlap code of its own); with the boxes module off no region is
    written, while the description, the analysis and the tags still are, and a subject's
    mask goes to the segmentation module's masks field."""
    seen = []
    bx = host.get_service("boxes")
    monkeypatch.setattr(bx, "merge", lambda *src, rule="overlap": seen.append(rule) or type(bx).merge(*src, rule=rule))
    fn = upload(seed=507)
    pc._apply_pipeline_result(media_path(fn), _analysis())
    assert seen == ["same_kind"]
    assert not hasattr(pc, "_merge_region") and not hasattr(engine, "_iou_boxes")
    fn2 = upload(seed=508)
    write_meta(client, fn2, regions=[box(class_name="cat", cx=.1, cy=.1, w=.1, h=.1)])
    monkeypatch.delitem(host.services, "boxes")
    mask = {"underscan": "M0 0 L1 0 L1 1 Z"}
    subj = dict(_analysis()["subjects"][0], mask_svg=mask)
    tags, desc, regions = pc._apply_pipeline_result(media_path(fn2), _analysis(subjects=[subj]))
    assert [r["class_name"] for r in read_meta(client, fn2)["regions"]] == ["cat"]
    assert [r["class_name"] for r in regions] == ["cat"]
    assert "a man" in desc and {"tag": "general:outdoor", "confirmed": False} in tags
    if host.get_service("segmentation") is not None:
        got = host.get_service("metadata").read(fn2, ["masks"])["masks"]
        assert [(m["class_name"], m["mask_svg"]) for m in got] == [("person", mask)]


def test_autotag_adds_through_boxes(client, upload, host, monkeypatch):
    """! @brief Background auto-tag hands the trained model's boxes to the boxes service (one
    over an existing region fills it) and claims nothing while that module is off."""
    bx = host.get_service("boxes")
    if bx is None:
        pytest.skip("boxes module off")
    fn = upload(seed=507)
    bx.set(fn, [box(class_name="a", cx=.2, cy=.2, w=.2, h=.2)])
    found = [{"class_name": "a", "cx": .21, "cy": .2, "w": .2, "h": .2},
             {"class_name": "pc_t_auto", "cx": .7, "cy": .7, "w": .2, "h": .2}]
    pb = {"weights": lambda: "w.pt", "detect": lambda bgr: [dict(b) for b in found]}
    real = host.get_service
    monkeypatch.setattr(host, "get_service", lambda n, d=None: pb if n == "personal_box" else real(n, d))
    monkeypatch.setattr(bx, "add_classes", lambda names: True)
    pc._autotag_process_one(fn)
    assert [r["class_name"] for r in bx.get(fn)] == ["a", "pc_t_auto"]
    assert host.db().execute("SELECT autotag_done FROM files WHERE rel_path=?", (fn,)).fetchone()[0] == 1
    monkeypatch.setitem(host.config, "autotag_enabled", True)
    monkeypatch.setattr(host, "get_service", lambda n, d=None: None if n == "boxes" else real(n, d))
    assert pc._claim_autotag_job() is None


def test_a_run_that_cannot_reach_the_model_fails(app, host, client, ungated, jpeg, monkeypatch):
    monkeypatch.setitem(app.state, "oai_endpoint", "http://127.0.0.1:9")
    monkeypatch.setitem(app.state, "oai_model", "m")
    rel = jpeg("unreached.jpg")
    asked = []

    def gone(*a, **k):
        asked.append(a)
        raise requests.ConnectionError("refused")
    monkeypatch.setattr(pc, "_llm_call", gone)
    j = client.post("/api/run_pipeline", json={"filename": rel}).get_json()
    assert not j["success"] and "127.0.0.1:9" in j["error"] and len(asked) == 1, j
    j = client.post("/api/bulk_pipeline", json={"filenames": [rel]}).get_json()
    assert not j["success"] and "127.0.0.1:9" in j["error"], j

    def refused(*a, **k):
        raise RuntimeError("no such model")
    monkeypatch.setattr(pc, "_llm_call", refused)
    j = client.post("/api/run_pipeline", json={"filename": rel}).get_json()
    assert not j["success"] and "no such model" in j["error"], j
