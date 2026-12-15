"""! @file
@brief The boxes module's overlay provider: what the core viewers draw for the regions,
as core draw items with semantic tones only (no colors in the module), each with the
canonical region index as its hit id; served through the core's /api/overlay with the
live state a viewer posts."""
import glob
import os
import re

from cimtest import box
from modules import overlay_kit as ov
from modules.boxes import regions as R

# Every state: confirmed, unconfirmed, debug with an oriented box, an outline, a mask.
REGIONS = [
    box(class_name="cat", cx=.5, cy=.5, w=.2, h=.3, confirmed=True),
    box(class_name="dog", cx=.25, cy=.7, w=.4, h=.3, confirmed=False),
    box(class_name="ship", cx=.6, cy=.2, w=.3, h=.2, debug=True,
        obb=[[.45, .15], [.7, .1], [.75, .25], [.5, .3]]),
    box(class_name="", cx=.1, cy=.1, w=.1, h=.1, polygon=[[.05, .05], [.15, .05], [.1, .15]]),
    box(class_name="seg", cx=.8, cy=.8, w=.2, h=.2, polygon=[[.7, .7], [.9, .7], [.8, .9]],
        mask_svg={"centerline": "M.7 .7L.9 .7L.8 .9Z"}),
    {"class_name": "broken", "cx": .5, "cy": None, "w": .1, "h": .1},
]


def _boxes(items):
    """! @brief The box item of each region (not its mask or outline), by region index."""
    out = {}
    for it in items:
        if it.get("group") != "mask" and it["region"] not in out:
            out[it["region"]] = it
    return out


def test_items_use_tokens_shapes_and_canonical_indices():
    items = R.draw_items(REGIONS, "stored", active=1)
    assert all(ov.normalize(it, "boxes") for it in items), "every item is a valid draw item"
    assert all(it["tone"] in ov.TONES and it.get("ink", "ink") in ov.TONES for it in items)
    by = _boxes(items)
    assert sorted(by) == [0, 1, 2, 3, 4]                            # 5 has no box
    assert all(by[i]["hit"] == i for i in by)
    assert [(by[i]["shape"], by[i]["tone"], by[i]["label"]) for i in range(5)] == [
        ("rect", "accent", "1"), ("rect", "warn", "2?"), ("polygon", "muted", "3D"),
        ("rect", "warn", "4?"), ("rect", "warn", "5?")]
    assert by[1]["line"] == "thick" and by[1]["caption"] == "dog (?)" and by[1]["dash"] == "dashed"
    assert by[0]["line"] == "normal" and by[0]["caption"] == "" and by[2]["dash"] == "dotted"
    # the outline of 3 is drawn; 4's mask draws its shape instead of the outline
    outlines = [it for it in items if it["region"] == 3]
    assert [it["shape"] for it in outlines] == ["rect", "polygon"]
    seg = [it for it in items if it["region"] == 4]
    assert [(it["shape"], it.get("group")) for it in seg] == [("path", "mask"), ("rect", None)]
    assert seg[0]["fill"] == .22 and seg[0]["fill_rule"] == "evenodd"


def test_pinned_and_review_states():
    pin = {"cx": .505, "cy": .5, "w": .21, "h": .3}
    by = _boxes(R.draw_items(REGIONS, "stored", pinned=pin, pinned_text="this one"))
    assert by[0]["tone"] == "selected" and by[0]["line"] == "heavy" and by[0]["caption"] == "▶ this one"
    by = _boxes(R.draw_items(REGIONS, "stored", pinned={"cx": .6, "cy": .2, "w": .3, "h": .2}))
    assert by[2]["tone"] == "muted"                                  # a debug box keeps its tone
    by = _boxes(R.draw_items(REGIONS, "stored", active=0, pinned=pin,
                             decisions={"0": "accept", "1": "deny", "2": "keep", "3": "pending"}))
    assert [by[i]["tone"] for i in range(5)] == ["ok", "danger", "accent", "warn", "warn"]
    assert by[0]["label"] == "1 cat" and by[0]["label_at"] == "above" and by[0]["ink"] == "ink_dark"
    assert by[0]["caption"] == "" and by[0]["line"] == "normal" and by[2]["dash"] == "dotted"


def test_module_names_no_colors():
    """Themes recolor the boxes: the module names tones, never a color."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for path in glob.glob(os.path.join(here, "*.py")):
        text = open(path, encoding="utf-8").read()
        assert not re.search(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", text), path
    assert not glob.glob(os.path.join(here, "static", "*.js"))


def test_live_context_through_the_core_route(client, upload):
    fn = upload(seed=9304)
    r = client.post("/api/overlay", json={"filename": fn, "context": {
        "regions": REGIONS[:3], "active": 1, "pinned": {"cx": .5, "cy": .5, "w": .2, "h": .3}}})
    j = r.get_json()
    assert r.status_code == 200 and j["success"]
    by = _boxes([i for i in j["items"] if i["provider"] == "boxes"])
    assert sorted(by) == [0, 1, 2]
    assert by[1]["caption"] == "dog (?)" and by[0]["caption"] == "▶ this one"
    # the review viewer's decisions; no file named
    j = client.post("/api/overlay", json={"context": {"regions": REGIONS[:1], "decisions": {"0": "deny"}}}).get_json()
    assert [i["tone"] for i in j["items"] if i["provider"] == "boxes"] == ["danger"]
    # without regions in the context the saved ones are drawn
    j = client.post("/api/overlay", json={"filename": fn, "context": {}}).get_json()
    assert [i for i in j["items"] if i["provider"] == "boxes"] == []
    assert client.post("/api/overlay", json={"context": "x"}).status_code == 400


def test_front_ends_get_the_services(client):
    ui = client.get("/api/module_ui").get_json()
    names = {s["name"]: s for s in ui["client_services"]}
    assert names["overlay"]["url"] == "/api/overlay" and names["overlay"]["items"] == "items"
    rr = names["region_review"]
    assert (rr["url"], rr["labels"]) == ("/api/review_boxes", "/api/box_labels")
    assert "box_overlay" not in names
