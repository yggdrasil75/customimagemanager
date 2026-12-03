"""! @file
@brief Faces module: its model listing route and the identity embedder on the
fixtures. (Per-provider contracts run in tests/test_providers.py.)"""
import numpy as np
import pytest
from cimtest import load_image


def test_face_models_route(client):
    j = client.get("/api/face_models").get_json()
    assert j["success"]
    assert isinstance(j["detectors"], list) and isinstance(j["recognition"], list)


def _faces(app, img):
    from cimtest import picked_model
    return picked_model(app, "detect.faces")(img) or []


def test_picked_models_separate_people(app):
    """! @brief Picked detect.faces + embed.faces: same person closer than another person."""
    from cimtest import picked_model
    emb = picked_model(app, "embed.faces")
    vecs = []
    for n in ("same_person_a.jpg", "same_person_b.jpg", "other_person.jpg"):
        img = load_image(n)
        f = _faces(app, img)
        assert f, f"no face found on {n}"
        v, mode = emb(img, [max(f, key=lambda b: b["w"] * b["h"])])[:2]
        if mode == "appearance":
            pytest.skip("picked embed.faces is appearance-only (no identity)")
        vecs.append(np.asarray(v[0], np.float32))
    cos = lambda a, b: float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))
    assert cos(vecs[0], vecs[1]) > cos(vecs[0], vecs[2])


def test_no_face_on_no_person(app):
    """! @brief The picked face detector (with the faces module's filters) finds nothing
    on a photo with no people."""
    assert _faces(app, load_image("no_person.jpg")) == []


def test_cheetah_choices_live_in_the_models_tab(client):
    """Cheetah's package is the provider's size and its runtime the provider's setting in
    Models -> People detection, not module settings."""
    caps = {c["id"]: c for c in client.get("/api/models").get_json()["capabilities"]}
    prov = {p["id"]: p for p in caps["detect.persons"]["providers"]}
    assert prov["cheetah"]["sizes"] == ["s", "l"]
    keys = [f["key"] for f in prov["cheetah"]["settings"]]
    assert keys == ["cheetah_runtime"]
    fields = {f["key"] for f in client.get("/api/modules").get_json()["settings_fields"]}
    assert "cheetah_pack" not in fields and "cheetah_runtime" not in fields