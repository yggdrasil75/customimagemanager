"""! @file
@brief Several per-photo pipelines (scope -> which one runs) and the pipeline agent
(tool by tool, its memory of the last run, the learned graph, semi / full modes).
    ./run_tests.sh modules/pipeline
"""
import numpy as np
import pytest

from cimtest import media_path, read_meta
from modules.pipeline import agent, graph_engine, pipelines as pls
from modules.pipeline import pipeline_core as pc
from modules.pipeline.engine import _known_text

IMG = np.zeros((64, 64, 3), np.uint8)


# -- the pipelines list ------------------------------------------------------------------
def test_clean_list_keeps_default_last_and_ids_unique():
    lst = pls.clean_list([{"name": "Default", "id": "default", "q": "ignored"},
                          {"name": "Family Trips!", "q": "person:ana", "mode": "semi", "max_steps": 99}])
    assert [p["id"] for p in lst] == ["family_trips", "default"]
    assert lst[0]["mode"] == "semi" and lst[0]["max_steps"] == 30 and lst[1]["q"] == ""
    assert pls.clean_list([])[-1]["id"] == "default"
    with pytest.raises(ValueError):
        pls.clean_list([{"name": "a"}, {"name": "A"}])
    assert pls.clean_one({"name": "x", "mode": "weird"})["mode"] == "graph"


# -- the agent, offline --------------------------------------------------------------------
class Script:
    """! @brief A fake LLM: answers the agent's step prompts from a script, other calls by want."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.prompts = []
        self.calls = []

    def __call__(self, prompt, img, want, choices=None):
        if want == "json" and prompt.startswith("You are the pipeline agent"):
            self.prompts.append(prompt)
            return self.steps.pop(0) if self.steps else {"tool": "finish", "params": {"description": "fallback"}}
        self.calls.append((prompt, want))
        if want == "name":
            return "Ana"
        if want == "tags":
            return ["beach", "summer"]
        if want == "boxes":
            return [{"cx": .5, "cy": .5, "w": .4, "h": .6, "class_name": "dog"}]
        return "a sunny beach"


HOOKS = {"person_fn": lambda img: [{"cx": .3, "cy": .5, "w": .2, "h": .6, "class_name": "person"},
                                   {"cx": .7, "cy": .5, "w": .2, "h": .6, "class_name": "person"}],
         "pose_fn": lambda img: {"people": []},
         "ocr_fn": lambda img: {"text": "PORTO 2024", "lines": []},
         "seg_fn": None, "panel_fn": None, "stage_fns": {}, "known": {"folder": "trips"}}
PIPE = {"id": "family_trips", "name": "Family trips", "q": "person:ana", "goal": "Name the family.",
        "max_steps": 8}


def test_agent_runs_tools_and_finishes():
    llm = Script([
        {"tool": "detect_persons", "params": {}, "why": "people first"},
        {"tool": "each_subject", "params": {"prompt": "Who is this?", "field": "name", "want": "name"}},
        {"tool": "ocr", "params": {}},
        {"tool": "segment", "params": {}},                   # not available (no seg_fn)
        {"tool": "llm", "params": {"prompt": "Tags for this photo", "want": "tags"}},
        {"tool": "finish", "params": {"description": "Ana and Ana in Porto.", "tags": ["family"],
                                      "image_type": "photo"}}])
    analysis, record = agent.run(IMG, PIPE, HOOKS, llm, {"last_run": None, "recurring": []})
    assert analysis["summary"] == "Ana and Ana in Porto." and analysis["image_type"] == "photo"
    assert [s.get("name") for s in analysis["subjects"]] == ["Ana", "Ana"]
    assert set(analysis["tags"]) == {"beach", "summer", "family"}
    assert analysis["ocr"]["text"] == "PORTO 2024"
    tools = [h["tool"] for h in record["history"]]
    assert tools == ["detect_persons", "each_subject", "ocr", "segment", "llm", "finish"]
    assert "no such tool" in record["history"][3]["result"]
    assert [s["tool"] for s in record["steps"]] == ["detect_persons", "each_subject", "ocr", "llm", "finish"]
    # every step's prompt carries the goal, the tools and the WHOLE history so far
    assert 'pipeline "Family trips"' in llm.prompts[0] and "Name the family." in llm.prompts[0]
    assert "first run" in llm.prompts[0] and "This run so far: nothing yet." in llm.prompts[0]
    assert "Tools used so far: 0 (at most 8)" in llm.prompts[0] and "there is no reward for using more" in llm.prompts[0]
    assert "step 1: detect_persons" in llm.prompts[2] and "step 2: each_subject" in llm.prompts[2]
    assert "Folder: trips" in llm.prompts[0]
    assert "  - segment" not in llm.prompts[0]                 # a missing hook = no tool


def test_agent_prompt_has_last_run_and_new_tools():
    last = {"at": 1717400000, "rel_path": "trips/a.jpg", "tools": ["detect_persons", "finish", "llm"],
            "steps": [{"tool": "detect_persons", "params": {}, "why": "people first"},
                      {"tool": "llm", "params": {"prompt": "Where?", "want": "text"}}]}
    llm = Script([{"tool": "finish", "params": {"description": "x"}}])
    agent.run(IMG, PIPE, HOOKS, llm, {"last_run": last, "recurring": [{"tool": "llm", "label": "Where?", "runs": 3}]})
    p = llm.prompts[0]
    assert "last time this pipeline ran" in p and "trips/a.jpg" in p
    assert "1. detect_persons {} - people first" in p and '2. llm {"prompt": "Where?"' in p
    assert "llm (Where?) x3" in p
    assert "- ocr [NEW]:" in p and "- llm [NEW]" not in p


def test_agent_max_tools_forces_finish():
    llm = Script([{"tool": "detect_boxes", "params": {"prompt": "the dog"}}] * 3
                 + [{"tool": "finish", "params": {"description": "A dog."}}])
    analysis, record = agent.run(IMG, dict(PIPE, max_steps=2), HOOKS, llm, {})
    tools = [(h["tool"], h["result"][:8]) for h in record["history"]]
    assert tools == [("detect_boxes", "1 subjec"), ("detect_boxes", "1 subjec"), ("detect_boxes", "refused:"),
                     ("finish", "done")]
    assert record["finished"] and analysis["summary"] == "A dog."
    assert "call finish now" in llm.prompts[2] and "  - detect_boxes" not in llm.prompts[2]   # only finish offered
    assert analysis["subjects"][0]["label"] == "dog"


def test_agent_min_tools_refuses_an_early_finish():
    llm = Script([{"tool": "finish", "params": {"description": "too soon"}},
                  {"tool": "ocr", "params": {}},
                  {"tool": "finish", "params": {"description": "Read the sign."}}])
    analysis, record = agent.run(IMG, dict(PIPE, min_steps=1, max_steps=5), HOOKS, llm, {})
    assert [h["tool"] for h in record["history"]] == ["finish", "ocr", "finish"]
    assert record["history"][0]["result"].startswith("refused: use at least 1")
    assert analysis["summary"] == "Read the sign."
    assert "Use at least 1 more before finishing" in llm.prompts[0]
    assert [s["tool"] for s in record["steps"]] == ["ocr", "finish"]   # the refused finish isn't kept


def test_agent_never_loops_forever():
    llm = Script([{"tool": "nope", "params": {}}] * 50)
    _a, record = agent.run(IMG, dict(PIPE, min_steps=2, max_steps=3), HOOKS, llm, {})
    assert len(record["history"]) == 3 + 2 + 4 and not record["finished"]


def test_min_steps_setting_is_bounded():
    assert pls.clean_one({"name": "x", "min_steps": 9, "max_steps": 4})["min_steps"] == 4
    assert pls.clean_one({"name": "x"})["min_steps"] == 0


def _runs(*seqs):
    return [{"steps": [{"tool": t, "params": p} for t, p in seq]} for seq in seqs]


def test_learned_steps_last_run_plus_recurring():
    q = {"prompt": "Who is this?", "field": "name", "want": "name"}
    runs = _runs([("detect_persons", {}), ("each_subject", q), ("finish", {})],      # newest
                 [("ocr", {}), ("detect_persons", {}), ("finish", {})],
                 [("ocr", {}), ("pose", {})])
    steps = [s["tool"] for s in agent.learned_steps(runs)]
    assert steps == ["ocr", "detect_persons", "each_subject"]          # pose ran once, long ago: dropped
    rec = agent.recurring(runs)
    assert {(r["tool"], r["runs"]) for r in rec} == {("ocr", 2), ("detect_persons", 2)}


def test_learned_graph_runs_on_the_graph_engine():
    steps = [{"tool": "detect_persons", "params": {}},
             {"tool": "each_subject", "params": {"prompt": "Who is this?", "field": "name", "want": "name"}},
             {"tool": "each_subject", "params": {"prompt": "Describe them", "field": "description"}},
             {"tool": "ocr", "params": {}},
             {"tool": "llm", "params": {"prompt": "What kind of photo?", "want": "choice", "choices": ["photo", "scan"]}}]
    g = agent.steps_to_graph(steps)
    assert graph_engine.is_graph(g)
    fe = next(n for n in g["nodes"] if n["type"] == "for_each")
    assert len(fe["graph"]["nodes"]) == 4                              # item start, 2 questions, item end
    llm = Script([])

    def call(prompt, img, want, choices=None, endpoint=None):
        return "photo" if want == "choice" else llm(prompt, img, want, choices)
    out = graph_engine.run_graph(g, IMG, call, person_fn=HOOKS["person_fn"], pose_fn=HOOKS["pose_fn"],
                                 ocr_fn=HOOKS["ocr_fn"], known={"folder": "trips"})
    assert out["summary"] == "a sunny beach" and out["image_type"] == "photo"
    assert [s.get("name") for s in out["subjects"]] == ["Ana", "Ana"]
    assert out["subjects"][0]["description"] == "a sunny beach"
    assert {"beach", "summer"} <= set(out["tags"]) and out["ocr"]["text"] == "PORTO 2024"
    # the final description saw the OCR text as context
    assert any("PORTO 2024" in p for p, w in llm.calls if p.startswith("Write the complete description"))


# -- the module, end to end ---------------------------------------------------------------
@pytest.fixture
def llm_on(app, monkeypatch):
    saved = {k: app.state.get(k) for k in ("oai_endpoint", "oai_model", "pipelines", "pipeline_tree")}
    app.state["oai_endpoint"], app.state["oai_model"] = "http://llm.invalid/v1", "fake"
    yield app
    app.state.update(saved)


def _save(client, **p):
    d = client.post("/api/pipelines/save", json={"pipeline": p}).get_json()
    assert d["success"], d
    return d


def test_scope_picks_the_pipeline(client, upload, llm_on, ungated):
    work = upload(seed=5101, name="w.png", folder="plw_work")
    other = upload(seed=5102, name="o.png", folder="plw_home")
    _save(client, name="Work", folder="plw_work")
    _save(client, name="Everything else at home", q="", folder="plw_home", enabled=False)
    m = client.get("/api/pipelines/match", query_string={"filename": work, "counts": 1}).get_json()
    assert m["pipeline"]["id"] == "work" and m["counts"]["work"] == 1
    assert client.get("/api/pipelines/match", query_string={"filename": other}).get_json()["pipeline"]["id"] == "default"
    ids = [p["id"] for p in client.get("/api/pipelines").get_json()["pipelines"]]
    assert ids == ["work", "everything_else_at_home", "default"]
    # order: put the second first
    d = client.post("/api/pipelines/order", json={"ids": ["everything_else_at_home", "work"]}).get_json()
    assert [p["id"] for p in d["pipelines"]] == ["everything_else_at_home", "work", "default"]
    # a new pipeline starts with a copy of the default graph; saving its own leaves the default alone
    g = client.get("/api/pipelines/graph", query_string={"id": "work"}).get_json()
    assert g["success"] and graph_engine.is_graph(g["graph"]) and "llm" in g["catalog"]
    mine = {"schema": "graph/1", "nodes": [{"id": "start", "type": "start"}, {"id": "end", "type": "end", "in": {}}]}
    assert client.post("/api/pipelines/graph/save", json={"id": "work", "graph": mine}).get_json()["success"]
    assert pls.graph_of(llm_on.state, pls.get(llm_on.state, "work"))["nodes"][0]["id"] == "start"
    assert llm_on.state.get("pipeline_tree") != mine
    assert client.post("/api/pipelines/delete", json={"id": "default"}).status_code == 400
    assert client.post("/api/pipelines/delete", json={"id": "work"}).get_json()["success"]


def test_agent_mode_through_smart_tag(client, upload, llm_on, monkeypatch, ungated):
    fn = upload(seed=5103, name="a.png", folder="plw_agent")
    _save(client, name="Agent test", folder="plw_agent", mode="semi", goal="Describe the beach.", max_steps=4)
    script = Script([{"tool": "ocr", "params": {}, "why": "signs"},
                     {"tool": "finish", "params": {"description": "A beach.", "tags": ["sea"]}}])
    monkeypatch.setattr(pc, "_llm_call", script)
    monkeypatch.setattr(pc, "_ocr_fn", lambda: HOOKS["ocr_fn"])
    j = client.post("/api/run_pipeline", json={"filename": fn}).get_json()
    assert j["success"], j
    assert j["analysis"]["pipeline"]["id"] == "agent_test" and j["analysis"]["pipeline"]["mode"] == "semi"
    assert "A beach." in j["description"]
    assert [s["tool"] for s in j["analysis"]["agent_steps"]] == ["ocr", "finish"]
    a = client.get("/api/pipelines/agent", query_string={"id": "agent_test"}).get_json()
    assert a["runs"] == 1 and a["last_run"]["rel_path"] == fn
    assert [s["tool"] for s in a["learned_steps"]] == ["ocr"] and a["learned_graph"]
    # the second run's prompt shows the first run's selections
    script.steps = [{"tool": "finish", "params": {"description": "Again."}}]
    client.post("/api/run_pipeline", json={"filename": fn})
    assert "1. ocr {} - signs" in script.prompts[-1]
    # semi: the graph stays until adopted; adopt makes it the pipeline's graph
    p = pls.get(llm_on.state, "agent_test")
    assert not (p.get("graph") or {}).get("learned")
    assert client.post("/api/pipelines/adopt", json={"id": "agent_test"}).get_json()["success"]
    assert pls.get(llm_on.state, "agent_test")["graph"]["learned"] is True
    # full: adopted after every run
    assert client.post("/api/pipelines/save", json={"old_id": "agent_test", "pipeline": {"mode": "full"}}).get_json()["success"]
    client.post("/api/pipelines/graph/save", json={"id": "agent_test", "graph": {"schema": "graph/1", "nodes": []}})
    script.steps = [{"tool": "ocr", "params": {}}, {"tool": "finish", "params": {"description": "x"}}]
    client.post("/api/run_pipeline", json={"filename": fn})
    assert pls.get(llm_on.state, "agent_test")["graph"].get("learned") is True
    assert client.post("/api/pipelines/forget", json={"id": "agent_test"}).get_json()["success"]
    assert client.get("/api/pipelines/agent", query_string={"id": "agent_test"}).get_json()["runs"] == 0


# -- pose, barcodes, look-alikes, the tool list ----------------------------------------------
# the COCO-17 keypoint order every pose provider reports (a pose result carries its names)
COCO_KP_NAMES = ["nose", "left_eye", "right_eye", "left_ear", "right_ear", "left_shoulder",
                 "right_shoulder", "left_elbow", "right_elbow", "left_wrist", "right_wrist",
                 "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle", "right_ankle"]


def _person(**pts):
    """! @brief A COCO-17 skeleton from named (x, y) points; the rest invisible."""
    return {"keypoints": [{"x": pts[n][0], "y": pts[n][1], "v": 0.9} if n in pts else {"x": 0, "y": 0, "v": 0}
                          for n in COCO_KP_NAMES]}


def _names():
    return COCO_KP_NAMES


STAND = dict(left_shoulder=(60, 40), right_shoulder=(40, 40), left_hip=(58, 100), right_hip=(42, 100),
             left_knee=(58, 150), right_knee=(42, 150), left_ankle=(58, 200), right_ankle=(42, 200),
             left_wrist=(70, 20), right_wrist=(30, 110))


def test_posture_words():
    names = _names()
    assert agent.posture(_person(**STAND), names) == "standing, one arm raised, facing the camera"
    sit = dict(STAND, left_knee=(80, 105), right_knee=(64, 105), left_ankle=(80, 160), right_ankle=(64, 160),
               left_wrist=(60, 90), right_wrist=(40, 90))
    assert agent.posture(_person(**sit), names) == "sitting, facing the camera"
    away = {k: (100 - x, y) for k, (x, y) in STAND.items()}
    assert agent.posture(_person(**away), names).endswith("facing away")
    lying = dict(left_shoulder=(40, 100), right_shoulder=(40, 110), left_hip=(100, 100), right_hip=(100, 110))
    assert agent.posture(_person(**lying), names).startswith("lying down")
    assert agent.posture(_person(nose=(1, 1)), names) == ""


def test_pose_tool_and_postures_on_subjects():
    pose = {"names": _names(), "people": [_person(**STAND)]}
    hooks = dict(HOOKS, pose_fn=lambda img: pose,
                 person_fn=lambda img: [{"cx": 50 / 64, "cy": 110 / 64, "w": 0.9, "h": 3.5, "class_name": "person"}])
    llm = Script([{"tool": "pose", "params": {}},
                  {"tool": "detect_persons", "params": {}},
                  {"tool": "finish", "params": {"description": "x"}}])
    img = np.zeros((220, 100, 3), np.uint8)
    analysis, record = agent.run(img, PIPE, hooks, llm, {})
    assert "person 1: standing, one arm raised, facing the camera" in record["history"][0]["result"]
    assert "posture=standing" in record["history"][1]["result"]
    assert analysis["subjects"][0]["posture"].startswith("standing")
    assert "step 1: pose {} -> 1 people. person 1: standing" in llm.prompts[1]   # the next step sees it


def test_barcodes_and_similar_tools():
    hooks = dict(HOOKS, barcodes_fn=lambda img: {"codes": [{"format": "QRCODE", "value": "https://x.example",
                                                            "cx": .5, "cy": .5, "w": .2, "h": .2}]},
                 similar_fn=lambda img, n: [{"rel_path": "trip/a.jpg", "score": 0.93, "description": "Ana at the beach",
                                             "tags": ["beach"], "albums": ["Lisbon 2024"]}][:n])
    llm = Script([{"tool": "barcodes", "params": {}}, {"tool": "similar_photos", "params": {"count": 3}},
                  {"tool": "finish", "params": {"description": "x"}}])
    _a, record = agent.run(IMG, PIPE, hooks, llm, {})
    assert record["history"][0]["result"] == "QRCODE: https://x.example"
    assert "Ana at the beach" in record["history"][1]["result"] and "Lisbon 2024" in record["history"][1]["result"]
    assert "- barcodes:" in llm.prompts[0] and "- similar_photos:" in llm.prompts[0]
    # agent-only tools stay out of the learned graph
    g = agent.steps_to_graph([{"tool": "barcodes", "params": {}}, {"tool": "ocr", "params": {}}])
    assert {n["type"] for n in g["nodes"]} == {"start", "ocr", "llm", "end"}


def test_missing_tools_say_why():
    hooks = dict(HOOKS, pose_fn=None, barcodes_fn=None, similar_fn=None,
                 stage_fns={"rate": lambda *a, **k: {}}, stage_labels={"rate": "Rate (image quality)"})
    av, miss = agent.available_tools(hooks), agent.missing_tools(hooks)
    assert "pose" not in av and "pose module" in miss["pose"] and "embedding" in miss["similar_photos"]
    assert av["rate"][0].startswith("Rate (image quality)")


def test_agent_tools_route_and_library_context(client, upload, llm_on, ungated):
    d = client.get("/api/pipelines/agent", query_string={"id": "default"}).get_json()
    t = d["tools"]
    assert "llm" in t["available"] and "finish" in t["available"]
    assert set(t["available"]) | set(t["missing"]) >= set(agent.TOOLS)
    fn = upload(seed=5104, name="ctx.png", folder="plw_ctx")
    llm_on.module_host.db().execute("UPDATE files SET d_original='2024-06-03' WHERE rel_path=?", (fn,))
    llm_on.module_host.db().commit()
    known = pc._known_context(pc.get_safe_path(pc.MEDIA_DIR, fn))
    assert known["taken"] == "2024-06-03"
    assert "Taken: 2024-06-03" in _known_text(known)



# -- results reach the file -----------------------------------------------------------------
def test_numpy_model_output_is_written_to_the_file(client, host, upload):
    """! @brief Detector / pose / segmentation output carries numpy numbers; one of them used to
    fail the whole sidecar write, so nothing the pipeline found was saved."""
    fn = upload(seed=5105)
    f = np.float32
    kp = [{"x": f(10), "y": f(20), "v": f(0.9)}]
    a = {"tags": ["beach"], "summary": "A man waves.",
         "pose": {"names": ["nose"], "people": [{"keypoints": kp, "conf": np.float64(0.8)}]},
         "subjects": [{"label": "person", "box": {"cx": f(.5), "cy": f(.5), "w": f(.4), "h": f(.6)},
                       "mask_svg": {"underscan": "M0 0L1 0L1 1Z"}, "posture": "standing, one arm raised",
                       "tags": ["wave"]}],
         "codes": [{"value": "https://x.example", "format": "QRCode", "cx": f(.2), "cy": f(.2), "w": f(.1), "h": f(.1)}]}
    pc._apply_pipeline_result(media_path(fn), a)
    m = read_meta(client, fn)
    assert m["pose"] and m["pose"]["people"][0]["keypoints"][0]["x"] == 10
    person = next(r for r in m["regions"] if r["class_name"] == "person")
    assert person["mask_svg"]["underscan"] == "M0 0L1 0L1 1Z"
    assert person["region_description"] == "Standing, one arm raised"
    code = next(r for r in m["regions"] if r["class_name"] == "barcode")
    assert code["barcode_value"] == "https://x.example"
    assert "A man waves." in m["description"]
    tg = host.get_service("tagging")
    if tg is not None:
        assert {"tag": "general:beach", "confirmed": False} in tg.get(fn)


def test_a_failed_write_is_reported(client, upload, monkeypatch):
    fn = upload(seed=5106)
    monkeypatch.setattr(pc, "update_file", lambda *a, **k: {"success": False, "error": "metadata write failed"})
    with pytest.raises(RuntimeError, match="writing the result to the file failed"):
        pc._apply_pipeline_result(media_path(fn), {"tags": [], "summary": "x"})