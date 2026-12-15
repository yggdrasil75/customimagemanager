"""! @file
@brief Pose module: the skeleton drawn through the core overlay layer (the "pose"
provider), gated on ai.pose, with semantic tones only."""
import glob
import os
import re

import features
from cimtest import signed_in_as
from modules.pose import skeleton as sk

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _pose(vis=(.9, .8, .1)):
    kps = [{"x": .4, "y": .2 + i * .3, "v": v} for i, v in enumerate(vis)]
    return {"kind": "body", "edges": [[0, 1], [1, 2]], "people": [{"keypoints": kps}]}


def _user(perms):
    return {"id": 9912, "username": "pose_overlay", "is_admin": False, "role": "custom", "source": "local",
            "group_id": None, "perms": {}, "features": features.effective_permissions("custom", perms)}


def test_limbs_are_segments_and_keypoints_dots_faded_by_visibility():
    items = sk.overlay_items(_pose())
    limbs = [i for i in items if i["shape"] == "polyline"]
    dots = [i for i in items if i["shape"] == "point"]
    assert len(limbs) == 1, "the limb to the hidden keypoint is left out"
    assert limbs[0]["points"] == [[.4, .2], [.4, .5]] and limbs[0]["tone"] == "accent3"
    assert limbs[0]["opacity"] == .8
    assert [d["at"] for d in dots] == [[.4, .2], [.4, .5]], "low-visibility keypoints are hidden"
    assert [d["opacity"] for d in dots] == [.9, .8] and {d["tone"] for d in dots} == {"accent2"}
    assert {d["radius"] for d in dots} == {3}


def test_bad_or_empty_poses_draw_nothing():
    assert sk.overlay_items(None) == [] and sk.overlay_items({"people": []}) == []
    junk = {"edges": [[0, 1], "x", [0]], "people": [None, {"keypoints": [{"x": "a", "y": 1}, 5, {"x": .1, "y": .1}]}]}
    items = sk.overlay_items(junk)
    assert [i["shape"] for i in items] == ["point"]
    # visibility over 1 (a provider's score) is capped as an opacity
    assert sk.overlay_items({"people": [{"keypoints": [{"x": .1, "y": .1, "v": 2}]}]})[0]["opacity"] == 1.0


def test_module_names_tones_not_colors_and_draws_no_canvas():
    for path in glob.glob(os.path.join(HERE, "*.py")) + glob.glob(os.path.join(HERE, "static", "*.js")):
        text = open(path, encoding="utf-8").read()
        assert "registerCanvasOverlay" not in text, path
        if path.endswith(".py"):
            assert not re.search(r"#[0-9a-fA-F]{6}\b", text), path


def test_stored_skeleton_through_the_core_route_gated_on_ai_pose(app, client, upload, fake_model):
    kps = [{"x": .5, "y": .1 + i * .045, "v": .9} for i in range(17)]
    fake_model("pose", lambda img, *a, **k: [{"keypoints": kps, "conf": .9}])
    fn = upload(seed=9411)
    assert client.post("/api/pose", json={"filename": fn}).get_json()["success"]
    j = client.get(f"/api/overlay/{fn}").get_json()
    mine = [i for i in j["items"] if i["provider"] == "pose"]
    assert {i["shape"] for i in mine} == {"polyline", "point"}
    assert len([i for i in mine if i["shape"] == "point"]) == 17
    assert len([i for i in mine if i["shape"] == "polyline"]) == len(sk.COCO_SKELETON)
    assert all(i["layer"] == 10 for i in mine)
    assert {"name": "pose", "label": "Skeleton", "layer": 10} in j["providers"]
    # the live state draws the stored skeleton too
    j = client.post("/api/overlay", json={"filename": fn, "context": {"regions": []}}).get_json()
    assert any(i["provider"] == "pose" for i in j["items"])
    with signed_in_as(app, _user({"ai.pose": "block"})):
        j = client.get(f"/api/overlay/{fn}").get_json()
        assert not any(i["provider"] == "pose" for i in j.get("items") or [])
        assert all(p["name"] != "pose" for p in j.get("providers") or [])
    with signed_in_as(app, _user({"ai.pose": "read"})):
        j = client.get(f"/api/overlay/{fn}").get_json()
        assert any(i["provider"] == "pose" for i in j["items"])
    client.post("/api/pose_remove", json={"filename": fn})
    assert not any(i["provider"] == "pose" for i in client.get(f"/api/overlay/{fn}").get_json()["items"])
