"""! @file
@brief Trainer: the last validation run's boxes drawn through the core overlay layer (the
"trainer" provider), per user, gated on ai.trainer, with semantic tones only."""
import glob
import os
import re
from types import SimpleNamespace

import features
from cimtest import signed_in_as
from modules.boxes import regions as R
from modules.trainer import trainer_core as tc
from modules.trainer import training_validate as tv

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def b(cls, cx, cy, w, h, **k):
    return {"class_name": cls, "cx": cx, "cy": cy, "w": w, "h": h, **k}


def _text(key, default, **p):
    return f"{key}:{p.get('cls')}{p.get('conf', '')}"


def _user(name, perms):
    return {"id": 9913, "username": name, "is_admin": False, "role": "custom", "source": "local",
            "group_id": None, "perms": {}, "features": features.effective_permissions("custom", perms)}


def _diff():
    gt = [b("A", .5, .5, .2, .2), b("A", .505, .5, .24, .24), b("B", .2, .2, .1, .1), b("C", .8, .2, .1, .1)]
    pred = [b("A", .5, .5, .2, .2, conf=.9), b("B", .2, .2, .07, .07, conf=.5), b("D", .8, .8, .1, .1, conf=.4),
            b("A", .21, .21, .1, .1, conf=.3)]
    return tv.diff_image(gt, pred, bx=SimpleNamespace(duplicates=R.split_duplicates, same_object=R.same_object))


def test_each_verdict_has_its_tone_line_and_label():
    d = _diff()
    items = tv.overlay_items(d["boxes"], _text)
    assert all(i["shape"] == "rect" and i["label_at"] == "above" and i["ink"] == "ink_dark" for i in items)
    by = {i["label"].split(":")[0] + i["label"].split(":")[1][:1]: i for i in items}
    missed = by["overlay_missedC"]
    assert (missed["tone"], missed["line"], missed.get("dash", "solid")) == ("danger", "heavy", "solid")
    assert missed["label"] == "overlay_missed:C"
    assert [round(v, 6) for v in missed["box"]] == [.75, .15, .1, .1]
    dup = by["overlay_your_dupA"]
    assert (dup["tone"], dup["line"], dup["dash"]) == ("accent3", "thick", "dotted")
    match = by["overlay_matchA"]
    assert match["tone"] == "ok" and match["dash"] == "dashed" and match["label"] == "overlay_match:A 0.90"
    added = by["overlay_addedD"]
    assert added["tone"] == "accent2" and added["label"] == "overlay_added:D 0.40"
    wrong = by["overlay_wrongA"]
    assert wrong["tone"] == "danger" and wrong["dash"] == "dashed"
    # B was found but boxed too small: matched, yet off
    assert by["overlay_matchB"]["tone"] == "warn"
    assert set(tv.VERDICT_TONES.values()) <= {"ok", "warn", "danger", "accent2", "accent3"}


def test_proposals_and_junk():
    items = tv.overlay_items(tv.propose_image([b("A", .5, .5, .2, .2)])["boxes"], _text)
    assert [(i["tone"], i["label"]) for i in items] == [("accent2", "overlay_added:A")]
    assert tv.overlay_items([{"verdict": "dropped", "gt": None}, {"verdict": "added", "pred": {"cx": "x"}}],
                            _text) == []


def test_module_draws_no_canvas_and_names_no_colors_in_python():
    for path in glob.glob(os.path.join(HERE, "static", "*.js")):
        assert "registerCanvasOverlay" not in open(path, encoding="utf-8").read(), path
    for path in (os.path.join(HERE, "training_validate.py"),):
        assert not re.search(r"#[0-9a-fA-F]{6}\b", open(path, encoding="utf-8").read())


def test_last_run_through_the_core_route_per_user_gated(app, client, upload, monkeypatch):
    fn = upload(seed=9412)
    d = _diff()
    monkeypatch.setattr(tc, "_LAST_VALIDATION", {"tr_a": {fn: d["boxes"]}})
    with signed_in_as(app, _user("tr_a", {"ai.trainer": "read"})):
        j = client.get(f"/api/overlay/{fn}").get_json()
        mine = [i for i in j["items"] if i["provider"] == "trainer"]
        assert len(mine) == len(tv.overlay_items(d["boxes"], _text))
        assert all(i["layer"] == 20 for i in mine)
        assert any(i["label"] == "MISSED C" for i in mine), "labels come from the trainer's locale"
        assert any(i["label"] == "+ D 0.40" for i in mine), "English defaults from code"
        assert {"name": "trainer", "label": "Validation", "layer": 20} in j["providers"]
    with signed_in_as(app, _user("tr_b", {"ai.trainer": "read"})):
        j = client.get(f"/api/overlay/{fn}").get_json()
        assert not any(i["provider"] == "trainer" for i in j["items"]), "another user's run"
    with signed_in_as(app, _user("tr_a", {"ai.trainer": "block"})):
        j = client.get(f"/api/overlay/{fn}").get_json()
        assert not any(i["provider"] == "trainer" for i in j.get("items") or [])
