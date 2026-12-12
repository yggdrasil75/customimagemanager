"""! @file
@brief Public figures: the gallery (matching with a lead over the runner-up, the file
format, model checks), Wikidata's reply, the one-face rule for reference pictures, a build
against stubbed Wikidata / Commons / models (resumable, group photos skipped), the person
pipeline's step (a suggestion only for an unnamed, big enough face; off by default) and
the import / export routes; the people module only names the step (it runs while
this module is on, through the task pipeline)."""
import json

import numpy as np
import pytest

from modules.people import person_pipeline as pp
from modules.public_figures import gallery as pf
from modules.public_figures import module as pfm

MODEL = {"provider": "insightface", "recognition": "buffalo_l", "mode": "arcface"}


def _unit(seed, dim=128):
    v = np.random.default_rng(seed).normal(size=dim).astype(np.float32)
    return v / np.linalg.norm(v)


def _gallery(n=3, dim=128):
    g = pf.Gallery(MODEL)
    for i in range(n):
        g.add({"name": f"Famous {i}", "qid": f"Q{i + 1}", "imdb": f"nm{i}", "sitelinks": 100 - i}, _unit(i, dim))
    return g


# -- the gallery --------------------------------------------------------------------
def test_match_needs_a_clear_best():
    g = _gallery()
    m = g.match(_unit(1) * 3.0)                       # any length: normalised first
    assert m and m["name"] == "Famous 1" and m["qid"] == "Q2" and m["sim"] > 0.99
    assert g.match(_unit(99)) is None                # nobody close
    twin = pf.Gallery(MODEL)
    twin.add({"name": "A", "qid": "Q1"}, _unit(1))
    twin.add({"name": "B", "qid": "Q2"}, _unit(1) + 0.01 * _unit(2))
    assert twin.match(_unit(1)) is None               # lookalikes: no lead, no name
    assert twin.match(_unit(1), margin=0.0)["name"] in ("A", "B")
    assert g.match(np.ones(5, np.float32)) is None    # another model's size
    assert pf.Gallery(MODEL).match(_unit(1)) is None


def test_file_roundtrip_and_checks(tmp_path):
    g = _gallery()
    p = str(tmp_path / "x" / "g.npz")
    g.save(p)
    back = pf.Gallery.load(p)
    assert back.people == g.people and back.same_model(MODEL)
    assert np.allclose(back.vecs, g.vecs, atol=1e-3)          # stored as float16
    assert back.match(_unit(2))["name"] == "Famous 2"
    assert pf.Gallery.load(str(tmp_path / "missing.npz")) is None
    with pytest.raises(ValueError):
        pf.Gallery.from_bytes(b"not a file")
    import io
    buf = io.BytesIO()
    np.savez(buf, vecs=np.zeros((1, 4), np.float16),
             meta=np.frombuffer(json.dumps({"format": "other"}).encode(), np.uint8))
    with pytest.raises(ValueError):
        pf.Gallery.from_bytes(buf.getvalue())
    assert not g.same_model(dict(MODEL, recognition="antelopev2"))
    assert pf.model_tag(MODEL) == "insightface-buffalo_l"
    assert pf.model_tag({"provider": "a/b c"}) == "a_b_c"


def test_wikidata_reply_and_pictures():
    reply = {"results": {"bindings": [
        {"item": {"value": "http://www.wikidata.org/entity/Q38111"}, "itemLabel": {"value": "Leonardo DiCaprio"},
         "img": {"value": "http://commons.wikimedia.org/wiki/Special:FilePath/L.jpg"},
         "imdb": {"value": "nm0000138"}, "sl": {"value": "120"}},
        {"item": {"value": "http://www.wikidata.org/entity/Q38111"}, "itemLabel": {"value": "Leonardo DiCaprio"},
         "img": {"value": "http://commons.wikimedia.org/wiki/Special:FilePath/L2.jpg"}, "sl": {"value": "120"}},
        {"item": {"value": "http://www.wikidata.org/entity/Q5"}, "itemLabel": {"value": "Q5"},
         "img": {"value": "x"}},                                   # no real label
        {"item": {"value": "http://www.wikidata.org/entity/Q7"}, "itemLabel": {"value": "No Picture"}},
    ]}}
    assert pf.parse_sparql(reply) == [{"qid": "Q38111", "name": "Leonardo DiCaprio",
                                       "img": "http://commons.wikimedia.org/wiki/Special:FilePath/L.jpg",
                                       "imdb": "nm0000138", "sitelinks": 120}]
    assert pf.thumb_url("http://commons.wikimedia.org/wiki/Special:FilePath/L.jpg") == \
        "https://commons.wikimedia.org/wiki/Special:FilePath/L.jpg?width=640"


def test_one_face_rule():
    face = {"cx": .5, "cy": .4, "w": .3, "h": .4}
    assert pf.one_face([face], 640, 480) is face
    assert pf.one_face([face, {"w": .2}], 640, 480) is None            # a group photo
    assert pf.one_face([face, {"w": .02}], 640, 480) is face            # a speck in the crowd
    assert pf.one_face([{"w": .05}], 640, 480) is None                  # too small to trust
    assert pf.one_face([], 640, 480) is None


# -- the build ----------------------------------------------------------------------
def test_build_skips_group_photos_and_resumes(tmp_path):
    cv2 = pytest.importorskip("cv2")
    ok, png = cv2.imencode(".png", np.full((200, 160, 3), 128, np.uint8))
    people = [("Q1", "Solo One", "one.jpg"), ("Q2", "Group Shot", "group.jpg"), ("Q3", "Solo Three", "three.jpg")]
    calls = {"sparql": 0, "imgs": []}

    def http(url, params=None, accept="", timeout=0):
        if url == pf.SPARQL:
            calls["sparql"] += 1
            off = int(params["query"].rsplit("OFFSET", 1)[1])
            rows = people if off == 0 else []
            return json.dumps({"results": {"bindings": [
                {"item": {"value": f"http://www.wikidata.org/entity/{q}"}, "itemLabel": {"value": n},
                 "img": {"value": f"http://commons.wikimedia.org/wiki/Special:FilePath/{f}"}, "sl": {"value": "50"}}
                for q, n, f in rows]}}).encode()
        calls["imgs"].append(url)
        return png.tobytes()

    def detect(img):
        name = calls["imgs"][-1]
        if "group" in name:
            return [{"w": .3}, {"w": .3}]
        return [{"cx": .5, "cy": .5, "w": .5, "h": .5}]

    def embed(img, boxes):
        return [_unit(len(calls["imgs"]))], "arcface"

    path = str(tmp_path / "g.npz")
    ctx = {"model": lambda: dict(MODEL), "path": lambda m: path, "detect": detect, "embed": embed}
    pf.JOB.update(stop=False, done=0, added=0, skipped=0)
    g = pf.build(ctx, 10, 30, http=http, pause=0)
    assert [p["qid"] for p in g.people] == ["Q1", "Q3"] and pf.JOB["skipped"] == 1
    assert "?width=640" in calls["imgs"][0] and calls["imgs"][0].startswith("https://")
    # a second build keeps what it has and fetches only the new ones
    calls["imgs"].clear()
    g2 = pf.build(ctx, 10, 30, http=http, pause=0)
    assert [p["qid"] for p in g2.people] == ["Q1", "Q3"]
    assert all("one.jpg" not in u and "three.jpg" not in u for u in calls["imgs"])
    # another face model starts a gallery of its own
    other = dict(ctx, model=lambda: dict(MODEL, recognition="antelopev2"))
    assert len(pf.build(other, 1, 30, http=http, pause=0)) == 1


# -- the person pipeline's step ------------------------------------------------------
def test_people_only_names_the_step():
    # people's default graph keeps its place (off), its own steps don't include it
    row = next(d for d in pp.DEFAULT if d["step"] == pfm.STEP)
    assert row["enabled"] is False
    order = [d["step"] for d in pp.DEFAULT]
    assert order.index("people.name_metadata") + 1 == order.index(pfm.STEP) < order.index("people.name_llm")
    assert pfm.STEP not in {s["id"] for s in pp.STEPS}
    # without the task pipeline module the fixed run passes it over
    rep = pp.run_fixed([], {})
    assert all(r["step"] != pfm.STEP for r in rep["steps"])


def test_step_is_registered_while_the_module_is_on(app, host):
    if pfm.CTX.get("host") is None:
        pytest.skip("public_figures module off")
    tp = host.get_service("task_pipeline")
    if tp is None:
        pytest.skip("task pipeline off")
    from modules.task_pipeline import engine
    assert engine.STEPS[pfm.STEP]["module_id"] == "public_figures"
    nodes = [n.get("type") for n in engine.default_graph(pfm.PERSON_PID)["nodes"]]
    assert nodes.index("people.name_metadata") < nodes.index(pfm.STEP) < nodes.index("people.name_llm")


def test_step_suggests_only_for_big_unnamed_faces(app, host, monkeypatch):
    if host.get_service("people") is None:
        pytest.skip("people module off")
    g = _gallery()
    monkeypatch.setitem(pfm.CTX, "host", host)
    monkeypatch.setitem(pfm.CTX, "gallery", lambda: g)
    monkeypatch.setitem(pfm.CTX, "model", lambda: dict(MODEL))
    img = np.zeros((400, 600, 3), np.uint8)
    it = {"rel": "pf_test/none.jpg", "img": img, "face_mode": "arcface", "face_ids": [101, 102, 103],
          "faces": [{"w": 0.2}, {"w": 0.05}, {"w": 0.2}],
          "face_info": [{"vec": _unit(1)}, {"vec": _unit(2)}, {"vec": _unit(77)}],
          "hints": {}}
    pfm.step_name_public([it], {"max_distance": 0.45, "margin": 0.08, "min_face": 64}, {})
    # face 0 is Famous 1; face 1 is too small (30 px); face 2 is nobody famous
    assert it["hints"] == {0: ("Famous 1", "public:Q2")}
    it2 = dict(it, hints={0: ("Mom", "metadata")})
    pfm.step_name_public([it2], {}, {})
    assert it2["hints"] == {0: ("Mom", "metadata")}                    # a name already there wins
    monkeypatch.setitem(pfm.CTX, "model", lambda: dict(MODEL, recognition="other"))
    it3 = dict(it, hints={})
    pfm.step_name_public([it3], {}, {})
    assert it3["hints"] == {}                                          # another model's gallery: unused


# -- the routes ---------------------------------------------------------------------
def test_import_export_and_status(app, client):
    if not pfm.CTX.get("path"):
        pytest.skip("public_figures module off")
    g = pf.Gallery(dict(pfm.CTX["model"]()))
    g.add({"name": "Famous", "qid": "Q42"}, _unit(1))
    r = client.post("/api/public_figures/import", data=g.to_bytes(),
                    content_type="application/octet-stream")
    assert r.status_code == 200 and r.get_json()["people"] == 1
    view = client.get("/api/public_figures/status").get_json()["view"]
    assert any(row.get("value") == 1 for row in view["rows"]) and view["link"]["url"].endswith("/export")
    out = client.get("/api/public_figures/export")
    assert out.status_code == 200 and pf.Gallery.from_bytes(out.data).people[0]["qid"] == "Q42"
    assert client.post("/api/public_figures/import", data=b"junk").status_code == 400
    import os
    os.remove(pfm.CTX["path"]())
    assert client.get("/api/public_figures/export").status_code == 404
