"""! @file
@brief The core image overlay layer (modules/overlay_kit.py, host.register_overlay,
/api/overlay): any module's provider returns draw items, the core checks and combines
them in z-order and serves them to every front end. Custom providers prove the format is
not box-shaped: hearts and stars around a face, a skeleton, a segmentation mask."""
import os
from types import SimpleNamespace

import pytest
from flask import Flask

import features
from desktop import overlay as dov
from desktop import schema
from modules import overlay_kit as ov
from modules.config_registry import ConfigRegistry
from modules.host import Host


def _host(tmp_path, can=None):
    """! @brief A Host on its own Flask app, files under tmp_path, `can(feature)` deciding
    what the requester may read."""
    app = Flask("overlay_test")
    errors = []
    core = SimpleNamespace(
        auth=SimpleNamespace(require_feature=lambda key, **kw: (lambda f: f)), features=features,
        capability_denials=lambda: {}, t=lambda key, default=None, **p: default or key)
    h = Host(app=app, db=lambda: None, config={}, logger=SimpleNamespace(
        info=lambda *a: None, warning=lambda *a: None, error=errors.append), thread_manager=None,
        media_dir=str(tmp_path), safe_path=lambda root, rel: os.path.join(root, rel), save_config=lambda: None,
        config_registry=ConfigRegistry(), core=core)
    if can is not None:
        h.can = can
    return h, app, errors


def face_hearts(rel, context):
    """! @brief A custom provider: a heart and a star around each face region."""
    out = []
    for i, r in enumerate(context.get("regions") or []):
        b = [r["cx"] - r["w"], r["cy"] - r["h"], 2 * r["w"], 2 * r["h"]]
        out += [ov.glyph("heart", b, tone="danger", fill=.5, hit=i, caption="crush"),
                ov.glyph("star", [b[0], b[1], .05, .05], tone="warn", fill=1, line="none")]
    return out


def skeleton(rel, context):
    """! @brief A pose-like provider: limbs as two-point polylines, keypoints as dots whose
    opacity is their visibility, a hidden keypoint left out."""
    kp = [(.4, .2, .9), (.4, .5, .8), (.5, .8, .1)]
    out = [ov.polyline([kp[a][:2], kp[b][:2]], tone="accent3") for a, b in ((0, 1), (1, 2))
           if kp[a][2] >= .2 and kp[b][2] >= .2]
    out += [ov.point(k[:2], radius=3, tone="accent2", opacity=k[2], line="none") for k in kp if k[2] >= .2]
    return out


def mask(rel, context):
    """! @brief A segmentation-like provider: a mask path with a hole, and a raster mask."""
    return [ov.path("M.1 .1L.9 .1L.9 .9L.1 .9Z M.4 .4L.6 .4L.6 .6L.4 .6Z", tone="accent", fill=.25,
                    fill_rule="evenodd", line="thin", group="mask", layer=-1),
            ov.image("data:image/png;base64,AAAA", [0, 0, 1, 1], opacity=.4, group="mask", layer=-1)]


def test_normalize_completes_and_rejects():
    it = ov.normalize({"shape": "rect", "box": [0, 0, .5, .5], "tone": "#ff0000", "line": "huge",
                       "dash": "wavy", "fill": 3}, "p", 2)
    assert (it["tone"], it["line"], it["dash"], it["fill"], it["layer"], it["provider"]) == \
        ("accent", "normal", "solid", 1.0, 2, "p")
    assert it["label"] == "" and it["hit"] is None and it["ink"] == "ink" and it["fill_rule"] == "nonzero"
    for bad in ({"shape": "rect"}, {"shape": "blob", "box": [0, 0, 1, 1]}, {"shape": "polygon", "points": [[0, 0]]},
                {"shape": "path", "d": " "}, {"shape": "point", "at": "x"}, "nope"):
        assert ov.normalize(bad, "p") is None
    star = ov.normalize(ov.glyph("star", [.1, .1, .2, .2]), "p")
    assert star["shape"] == "path" and star["d"] == ov.GLYPHS["star"] and star["glyph"] == "star"
    emoji = ov.normalize(ov.glyph("\U0001F496", [.1, .1, .2, .2]), "p")
    assert emoji["shape"] == "glyph" and emoji["glyph"] == "\U0001F496"
    assert ov.normalize(ov.point([.5, .5]), "p")["fill"] == 1.0
    assert ov.normalize({"shape": "point", "at": [.5, .5]}, "p")["fill"] == 1.0


def test_registry_combines_providers_in_z_order(tmp_path):
    h, _app, errors = _host(tmp_path, can=lambda f, level="read": f != "secret.feat")
    h._current_module = "hearts"
    h.register_overlay("hearts", face_hearts, layer=5, label="Hearts")
    h._current_module = "seg"
    h.register_overlay("seg", mask)
    h._current_module = "pose"
    h.register_overlay("pose", skeleton, layer=1)
    h._current_module = "hidden"
    h.register_overlay("hidden", lambda rel, c: [ov.rect([0, 0, 1, 1])], feature="secret.feat")
    h._current_module = "broken"
    h.register_overlay("broken", lambda rel, c: 1 / 0)
    with pytest.raises(ValueError):
        h.register_overlay("x", "not callable")
    out = h.overlay(None, {"regions": [{"cx": .5, "cy": .5, "w": .1, "h": .1}]})
    assert [p["name"] for p in out["providers"]] == ["hearts", "seg", "pose"]
    assert [i["provider"] for i in out["items"]] == ["seg", "seg", "pose", "pose", "pose", "hearts", "hearts"]
    assert [i["layer"] for i in out["items"]] == [-1, -1, 1, 1, 1, 5, 5]
    heart = out["items"][-2]
    assert heart["shape"] == "path" and heart["hit"] == 0 and heart["caption"] == "crush"
    assert heart["box"] == pytest.approx([.4, .4, .2, .2])
    assert len(errors) == 1 and "broken" in errors[0]
    # front ends are offered the one core service, once
    assert [s for s in h.ui["client_services"] if s["name"] == "overlay"] == \
        [{"name": "overlay", "url": "/api/overlay", "items": "items", "feature": "tab.gallery",
          "module_id": None}]
    assert ("secret.feat", "hidden", "overlay hidden") in h.feature_refs


def test_drawn_layer_is_listed_only_while_it_draws(tmp_path):
    """! A toggle="drawn" provider (the trainer's Validation) is offered a layer toggle only
    for a file it draws over; an "always" one is listed either way."""
    h, _app, _errors = _host(tmp_path)
    h._current_module = "trainer"
    h.register_overlay("val", lambda rel, c: [ov.rect([0, 0, .5, .5])] if rel == "covered.png" else [],
                       label="Validation", toggle="drawn")
    h._current_module = "boxes"
    h.register_overlay("boxes", lambda rel, c: [], label="Boxes")
    with pytest.raises(ValueError):
        h.register_overlay("bad", lambda rel, c: [], toggle="sometimes")
    names = lambda rel: [p["name"] for p in h.overlay(rel)["providers"]]
    assert names("other.png") == ["boxes"]
    assert names(None) == ["boxes"]
    assert names("covered.png") == ["val", "boxes"]
    assert [i["provider"] for i in h.overlay("covered.png")["items"]] == ["val"]


def test_route_get_and_post(tmp_path):
    h, app, _errors = _host(tmp_path)
    (tmp_path / "a.png").write_bytes(b"x")
    seen = []
    h.register_overlay("spy", lambda rel, c: seen.append((rel, c)) or [ov.ellipse([.1, .1, .2, .2], hit=rel)])
    c = app.test_client()
    j = c.get("/api/overlay/a.png").get_json()
    assert j["success"] and j["items"][0]["shape"] == "ellipse" and j["items"][0]["hit"] == "a.png"
    assert seen[-1] == ("a.png", {})
    assert c.get("/api/overlay/missing.png").status_code == 404
    j = c.post("/api/overlay", json={"filename": "a.png", "context": {"active": 2}}).get_json()
    assert j["success"] and seen[-1] == ("a.png", {"active": 2})
    c.post("/api/overlay", json={"filename": "missing.png", "context": {}})
    assert seen[-1] == (None, {})
    assert c.post("/api/overlay", json={"context": [1]}).status_code == 400
    # no provider: the route answers an empty list, nothing is offered to front ends
    h2, app2, _e = _host(tmp_path)
    assert app2.test_client().post("/api/overlay", json={}).get_json()["items"] == []
    assert not h2.ui["client_services"]



def _norm(items, provider="p"):
    return [ov.normalize(i, provider) for i in items]


def test_desktop_plan_draws_every_shape_in_theme_tones():
    items = _norm([ov.rect([.1, .2, .3, .4], tone="warn", line="thick", dash="dashed", label="2?", caption="dog"),
                   ov.ellipse([0, 0, .5, .5], tone="ok", fill=.5),
                   ov.text([.5, .5], "hi", size=10, tone="muted")])
    ops = dov.plan(items, 10, 20, 100, 50)
    warn = schema.OVERLAY_TONES["warn"] + (255,)
    lines = [o for o in ops if o[0] == "polyline"]
    assert len(lines) > 1 and all(o[2] == warn and o[3] == 3 for o in lines)    # dashed into pieces
    assert lines[0][1][0] == (20, 30)
    rects = [o for o in ops if o[0] == "rect"]
    assert rects[0][1] == (20, 30) and rects[1][2] == (20 + 7 * 3 + 8, 30)        # badge, caption tab
    assert [o[2] for o in ops if o[0] == "text"] == ["2?", "dog", "hi"]
    ell = next(o for o in ops if o[0] == "ellipse")
    assert ell[1:3] == ((10, 20), (60, 45)) and ell[4] == schema.OVERLAY_TONES["ok"] + (128,)


def test_desktop_plan_heart_skeleton_and_mask():
    hearts = _norm(face_hearts(None, {"regions": [{"cx": .5, "cy": .5, "w": .1, "h": .1}]}), "hearts")
    ops = dov.plan(hearts, 0, 0, 100, 100)
    fills = [o for o in ops if o[0] == "polygon"]
    assert fills and fills[0][2] == schema.OVERLAY_TONES["danger"] + (128,)
    xs = [p[0] for p in fills[0][1]]
    assert min(xs) >= 40 - 1e-6 and max(xs) <= 60 + 1e-6                          # inside the face box
    bones = dov.plan(_norm(skeleton(None, {}), "pose"), 0, 0, 100, 100)
    assert [o[0] for o in bones] == ["polyline", "circle", "circle"]
    assert bones[1][4][3] == round(255 * .9) and bones[2][4][3] == round(255 * .8)
    m = dov.plan(_norm(mask(None, {}), "seg"), 0, 0, 100, 100)
    # two rings, then the raster mask (the desktop draws it as the page does: Masks toggle)
    assert [o[0] for o in m] == ["polygon", "polygon", "polyline", "polyline", "image"]
    assert m[-1] == ("image", "data:image/png;base64,AAAA", (0, 0), (100, 100), .4)
    assert dov.plan(_norm(mask(None, {}), "seg"), 0, 0, 100, 100, masks=False) == []
    assert dov.plan(hearts, 0, 0, 100, 100, hidden={"hearts"}) == []


def test_desktop_path_and_hit():
    rings = dov.path_rings("M0 0L1 0L1 1Z m.2 .2 h.1 v.1 h-.1 z Q0 0 1 1")
    assert [len(r[0]) for r in rings][:2] == [3, 4] and all(c for _r, c in rings[:2])
    assert rings[1][0][2] == pytest.approx((.3, .3))
    items = _norm([ov.rect([0, 0, 1, 1], hit=0), ov.rect([.4, .4, .2, .2], hit=1, region=1)], "boxes")
    assert dov.hit_at(items, 50, 50, 0, 0, 100, 100) == {"provider": "boxes", "hit": 1, "region": 1}
    assert dov.hit_at(items, 10, 10, 0, 0, 100, 100)["hit"] == 0
    assert dov.hit_at(items, 10, 10, 0, 0, 100, 100, hidden={"boxes"}) is None
    outer_last = _norm([ov.rect([.4, .4, .2, .2], hit=1, region=1), ov.rect([0, 0, 1, 1], hit=0, region=0)], "boxes")
    assert dov.hit_at(outer_last, 50, 50, 0, 0, 100, 100)["region"] == 1   # a box inside another stays reachable


def test_highlight_is_drawn_by_the_front_end():
    """Hover and selection are drawn by the front end from the items it holds: the item
    named by region or hit id takes the "selected" tone, a heavier line, a stronger fill and
    its `hover` text as caption; the web and the desktop use the kit's rule."""
    assert dov.HIGHLIGHT == ov.HIGHLIGHT
    js = open(os.path.join(os.path.dirname(__file__), "..", "static", "viewer.js"), encoding="utf-8").read()
    assert "line: { none: 'none', thin: 'normal', normal: 'thick', thick: 'heavy', heavy: 'heavy' }" in js
    items = _norm([ov.rect([.1, .1, .2, .2], tone="warn", fill=.25, label="1", hover="cat", hit=0, region=0),
                   ov.rect([.5, .5, .2, .2], tone="accent", label="2", hover="dog", hit=1, region=1)], "boxes")
    assert items[0]["hover"] == "cat" and _norm([ov.rect([0, 0, 1, 1])], "x")[0]["hover"] == ""
    ops = dov.plan(items, 0, 0, 100, 100, highlight=[{"region": 0}])
    sel = schema.OVERLAY_TONES["selected"] + (255,)
    lines = [o for o in ops if o[0] == "polyline"]
    assert lines[0][2] == sel and lines[0][3] == 3 and lines[-1][3] == 1.5
    assert next(o for o in ops if o[0] == "polygon")[2][3] == round(255 * .4)
    assert [o[2] for o in ops if o[0] == "text"] == ["1", "cat", "2"]
    assert [o[2] for o in dov.plan(items, 0, 0, 100, 100) if o[0] == "text"] == ["1", "2"]
    other = _norm([ov.point([.5, .5], hit="k", fill=.5)], "pose")
    assert dov.styled(other[0], [{"provider": "pose", "hit": "k"}])["fill"] == pytest.approx(.8)
    assert dov.styled(other[0], [{"provider": "boxes", "hit": "k"}]) is other[0]

