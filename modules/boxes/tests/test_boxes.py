"""! @file
@brief The boxes module: duplicate detection and merging, the canonical order and the
other orders, oriented boxes, the overlay draw items (modules/boxes/tests/test_overlay.py
has more), the YOLO label files and class list, the service on real files, the routes it took over from the core, and legacy IPTC
regions converted to mwg-rs by a write through it."""
import math
import os

import numpy as np
import pytest

import common
from cimtest import box, media_path, read_meta
from modules.boxes import labels as L
from modules.boxes import regions as R
from modules.metadata import sidecar

pytest.importorskip("pyexiv2")


@pytest.fixture
def svc(host):
    return host.get_service("boxes")


def _drop_cache(host, fn):
    """! @brief Forget /api/metadata's cached answer after the sidecar was written by hand."""
    host.core.meta_cache_drop(fn)



def test_regions_overlap():
    a = box()
    assert R.regions_overlap(a, box(cx=.51))                       # centre match
    assert R.regions_overlap(a, box(w=.5))                         # IoU high
    assert not R.regions_overlap(a, box(cx=.1, cy=.1, w=.1, h=.1))
    # two small faces side by side: close centres and equal sizes, but no overlap at all
    ann, bob = box(cx=.5, cy=.5, w=.03, h=.03), box(cx=.535, cy=.5, w=.03, h=.03)
    assert not R.regions_overlap(ann, bob)
    assert len(R.merge_regions([ann], [bob])) == 2
    # close and substantially overlapping (IoU under 0.5): still the same region
    assert R.regions_overlap(ann, box(cx=.511, cy=.5, w=.03, h=.03))
    # box logic is this module's alone: common and the metadata package hold none
    assert not any(hasattr(common, n) for n in ("merge_regions", "regions_overlap", "settle_obb",
                                                "obb_corners", "points_bounds", "obb_angle"))
    assert not any(hasattr(sidecar, n) for n in ("settle_obb", "REGION_IOU", "_represented"))


_R3_PACKET = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:acdRS="http://ns.acdsee.com/regions/1.0/"
  xmlns:mwg-rs="http://www.metadataworkinggroup.com/schemas/regions/" xmlns:stArea="http://ns.adobe.com/xmp/sType/Area#">
<mwg-rs:Regions rdf:parseType="Resource"><mwg-rs:RegionList><rdf:Bag>
 <rdf:li><rdf:Description mwg-rs:Name="Ann" mwg-rs:Type="Face">
  <mwg-rs:Area stArea:x="0.50" stArea:y="0.5" stArea:w="0.03" stArea:h="0.03" stArea:unit="normalized"/>
 </rdf:Description></rdf:li></rdf:Bag></mwg-rs:RegionList></mwg-rs:Regions>
<acdRS:Regions rdf:parseType="Resource"><acdRS:RegionList><rdf:Bag>
 <rdf:li rdf:parseType="Resource"><acdRS:Name>Bob</acdRS:Name><acdRS:Type>Face</acdRS:Type>
  <acdRS:DLYArea rdf:parseType="Resource"><acdRS:X>0.535</acdRS:X><acdRS:Y>0.5</acdRS:Y>
   <acdRS:W>0.03</acdRS:W><acdRS:H>0.03</acdRS:H></acdRS:DLYArea></rdf:li>
</rdf:Bag></acdRS:RegionList></acdRS:Regions>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def test_close_faces_never_merge_or_vanish(tmp_path, monkeypatch):
    """! @brief Two small faces side by side (mwg-rs Ann, ACDSee
    Bob) both read; an unrelated write keeps Bob in the sidecar; a regions write converts
    him (he is in the written list); and had a merger absorbed him into Ann, the ACDSee
    regions would stay on disk."""
    monkeypatch.setattr(sidecar, "_normalizers", {})
    pic = str(tmp_path / "a.jxl")
    open(pic, "wb").close()
    side = sidecar.sidecar_path(pic)
    with open(side, "w", encoding="utf-8") as f:
        f.write(_R3_PACKET)
    regs = sidecar.read_metadata(pic)["regions"]
    assert [r.get("region_name") or r["class_name"] for r in regs] == ["Ann", "Bob"]
    sidecar.write(pic, {"flag": {"delete": False, "reason": "x"}})
    assert "Bob" in open(side, encoding="utf-8").read()
    sidecar.write(pic, {"regions": sidecar.read_metadata(pic)["regions"]})
    text = open(side, encoding="utf-8").read()
    assert "acdRS" not in text and text.count("<mwg-rs:Area") == 2
    assert [r.get("region_name") or r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] \
        == ["Ann", "Bob"]
    # a merger that swallows Bob: the regions write can't represent him, so ACDSee stays
    with open(side, "w", encoding="utf-8") as f:
        f.write(_R3_PACKET)
    monkeypatch.setattr(sidecar, "_merger", [lambda *src: [dict(r) for r in src[0]]])
    sidecar.write(pic, {"regions": sidecar.read_metadata(pic)["regions"]})
    assert "Bob" in open(side, encoding="utf-8").read()


def test_merge_regions_precedence_and_backfill():
    hi = [box(class_name="object", uuid=None)]
    lo = [box(class_name="girl", uuid="u9", region_type="", confirmed=True,
              region_description="d", polygon=[[.4, .2], [.6, .2], [.5, .8]])]
    out = R.merge_regions(hi, lo)
    assert len(out) == 1
    r = out[0]
    assert r["class_name"] == "girl" and r["uuid"] == "u9" and r["polygon"]
    assert r["confirmed"] is True and r["region_description"] == "d"
    assert hi[0]["class_name"] == "object"                         # the inputs stay as they were
    # non-overlapping second source is appended, same-source duplicates are not folded
    out = R.merge_regions([box(), box(cx=.52)], [box(cx=.1, cy=.1, w=.1, h=.1)])
    assert len(out) == 3
    # a region without a box is kept, never compared
    assert len(R.merge_regions([{"class_name": "x"}], [box()])) == 2


def test_one_way_to_merge_regions(host, svc):
    """! @brief The boxes service is the one way to merge regions: the core no longer hands
    out merge_regions or fold_background, and the service's merge is the module's."""
    assert not hasattr(host.core, "merge_regions") and not hasattr(host.core, "fold_background")
    out = svc.merge([box(class_name="object")], [box(class_name="cat", cx=.51)])
    assert [r["class_name"] for r in out] == ["cat"]


def test_same_kind_rule_folds_a_detection_run():
    """! @brief Rule "same_kind" (the pipeline's, moved here): a detected box folds only into
    an earlier region of its class or region type at IoU >= 0.5 (the best one, each taken
    once), keeps that region's box, class and confirmation, fills its empty fields and adds
    new region tags; two close detections of one run never fold into one box."""
    jill = box(class_name="girl", region_name="jill", confirmed=True, region_tags=[{"tag": "red"}])
    det = box(class_name="girl", cx=.52, region_description="smiling", conf=.8,
              region_tags=[{"tag": "Red"}, {"tag": "hat"}])
    cat = box(class_name="cat", cx=.51)
    out = R.merge_regions([jill], [det, cat], rule="same_kind")
    assert [r["class_name"] for r in out] == ["girl", "cat"], "another kind is never folded"
    g = out[0]
    assert g["region_name"] == "jill" and g["confirmed"] is True and g["cx"] == .5
    assert g["region_description"] == "smiling" and g["conf"] == .8
    assert [t["tag"] for t in g["region_tags"]] == ["red", "hat"]
    assert jill["region_tags"] == [{"tag": "red"}], "the inputs stay as they were"
    two = R.merge_regions([box()], [box(cx=.5), box(cx=.52)], rule="same_kind")
    assert len(two) == 2, "the existing box is taken once per run"
    # the center rule is not part of it: a small, shifted box (IoU < .5) stays apart
    assert len(R.merge_regions([box(w=.1, h=.1)], [box(cx=.52, w=.16, h=.16)], rule="same_kind")) == 2
    assert len(R.merge_regions([box(w=.1, h=.1)], [box(cx=.52, w=.16, h=.16)])) == 1
    by_type = R.merge_regions([box(class_name="", region_type="BarCode")],
                              [box(class_name="barcode", region_type="barcode", barcode_value="x")],
                              rule="same_kind")
    assert len(by_type) == 1 and by_type[0]["barcode_value"] == "x"


def test_adopt_masks(svc, host, upload, app):
    """! @brief Masks kept in the metadata `masks` field while this module was off become
    regions: a mask over a maskless region of its class fills it, a mask already in the
    regions is skipped, any other is added unconfirmed; the field goes only when every
    mask is in the regions as written."""
    md = host.get_service("metadata")
    fn = upload(seed=611, name="adopt_masks.png")
    m_person = {"class_name": "person", "cx": .5, "cy": .5, "w": .4, "h": .8,
                "mask_svg": {"underscan": "M0 0 L1 0 L1 1 Z"}, "polygon": [[.3, .1], [.7, .1], [.5, .9]]}
    m_dog = {"class_name": "dog", "cx": .1, "cy": .1, "w": .1, "h": .1, "mask_svg": {"underscan": "M0 0 L1 1 Z"}}
    svc.set(fn, [box(region_name="jill", confirmed=True)])
    assert md.write(fn, {"masks": [m_person, m_dog]})["success"]
    res = svc.adopt_masks(fn)
    regs = svc.get(fn)
    assert res == {"adopted": 2, "released": True}
    assert [(r["class_name"], r.get("region_name"), r["confirmed"]) for r in regs] == [
        ("person", "jill", True), ("dog", "", False)]
    assert R.mask_d(regs[0]) == "M0 0 L1 0 L1 1 Z" and regs[0]["polygon"] == m_person["polygon"]
    assert md.read(fn, ["masks"])["masks"] is None
    # a mask that differs from the one its region holds is added as its own region
    other = dict(m_person, mask_svg={"underscan": "M0 0 L1 1 L0 1 Z"})
    md.write(fn, {"masks": [m_dog, other]})
    assert svc.adopt_masks(fn)["released"] is True
    assert [r["class_name"] for r in svc.get(fn)] == ["person", "dog", "person"]
    assert svc.adopt_masks(fn) == {"adopted": 0, "released": False}


def test_fold_background_and_settle_in(svc):
    """! @brief Background detections fold into the people pass's lists here (moved from the
    core): a person mask joins the person box it overlaps, anything else is its own
    region; an oriented detection settles in the given picture size."""
    person = box(class_name="person", cx=.5, cy=.5, w=.4, h=.8)
    persons, extra = [person], []
    svc.fold_background([dict(person, mask_svg={"underscan": "M0 0"}, polygon=[[.4, .2], [.6, .2], [.5, .8]]),
                         box(class_name="cat", cx=.1, cy=.1, w=.1, h=.1, conf=.5)], persons, extra)
    assert len(persons) == 1 and person["mask_svg"] == {"underscan": "M0 0"} and person["polygon"]
    assert [(r["class_name"], r["confirmed"], r["conf"]) for r in extra] == [("cat", False, .5)]
    inst = [{"class_name": "ship", "cx": .5, "cy": .5, "w": .5, "h": .25, "angle": math.pi / 2}]
    svc.settle_in(inst, 48, 32)
    assert len(inst[0]["obb"]) == 4 and "angle" not in inst[0]


def test_orders():
    a = box(class_name="b", cx=.8, cy=.2, w=.1, h=.1, confirmed=False)
    b = box(class_name="a", cx=.2, cy=.6, w=.3, h=.3, confirmed=True)
    c = box(class_name="c", cx=.2, cy=.2, w=.1, h=.1, confirmed=True)
    regs = [a, b, c]
    assert R.order(regs) == regs and R.order(regs, "stored") is not regs
    assert R.order(regs, "position") == [c, a, b]
    assert R.order(regs, "class") == [b, a, c]
    assert R.order(regs, "confirmed") == [b, c, a]
    assert R.order(regs, "area") == [b, a, c]
    assert R.order_indices(regs, "position") == [2, 0, 1]
    with pytest.raises(ValueError):
        R.order(regs, "nope")


def test_canonical_order_is_the_index_of_every_api(client, host, upload, svc):
    """! @brief The stored order: mwg-rs first, then legacy sources, each as written. The
    indices of /api/metadata are the ones /api/review_boxes and the service take."""
    fn = upload(seed=9301)
    regs = [box(class_name="z", cx=.8, cy=.8, w=.1, h=.1),
            box(class_name="a", cx=.2, cy=.2, w=.1, h=.1, confirmed=True)]
    assert svc.set(fn, regs)["success"]
    assert [r["class_name"] for r in read_meta(client, fn)["regions"]] == ["z", "a"]
    assert [r["class_name"] for r in svc.get(fn)] == ["z", "a"]
    j = client.post("/api/review_boxes", json={"filename": fn, "decisions": [
        {"index": 0, "action": "accept", "name": "zebra"}]}).get_json()
    assert j["success"] and j["accepted"] == 1 and j["remaining_unconfirmed"] == 0
    assert [(r["class_name"], r["confirmed"]) for r in svc.get(fn)] == [("zebra", True), ("a", True)]



def test_settle_obb_pure():
    b = box(cx=.5, cy=.5, w=.5, h=.25, angle=math.pi / 2)
    R.settle_obb([b], 48, 32)
    assert len(b["obb"]) == 4 and "angle" not in b
    assert b["w"] == pytest.approx(8 / 48, abs=1e-4) and b["h"] == pytest.approx(24 / 32, abs=1e-4)
    c = box(angle=.3)
    R.settle_obb([c], 0, 0)                     # size unknown: no corners, the angle kept for later
    assert "obb" not in c and c["angle"] == .3
    assert not R.needs_settle([b]) and R.needs_settle([c])


def test_settle_obb_normalizer_on_write(host, upload):
    fn = upload(seed=9302, name="obb.png")      # 48 x 32
    host.update_file(fn, set={"regions": [box(class_name="ship", cx=.5, cy=.5, w=.5, h=.25,
                                              angle=math.pi / 2)]})
    r = host.core.read_metadata(media_path(fn))["regions"][0]
    assert len(r["obb"]) == 4 and abs(abs(R.obb_angle(r["obb"], 48, 32)) - math.pi / 2) < 1e-3


def test_angle_stored_while_off_is_settled_once_on(host, upload, monkeypatch):
    """! @brief A region written with the module off keeps its angle (cim:Angle); the next
    regions write with the module on turns it into corners."""
    fn = upload(seed=9312, name="obb_off.png")  # 48 x 32
    with monkeypatch.context() as m:
        m.setattr(sidecar, "_normalizers", {})
        host.update_file(fn, set={"regions": [box(class_name="ship", w=.5, h=.25, angle=math.pi / 2)]})
    r = host.core.read_metadata(media_path(fn))["regions"][0]
    assert r["angle"] == pytest.approx(math.pi / 2) and "obb" not in r
    host.update_file(fn, set={"regions": [dict(r, class_name="boat")]})
    r = host.core.read_metadata(media_path(fn))["regions"][0]
    assert len(r["obb"]) == 4 and "angle" not in r



def test_overlay_pure():
    regs = [box(class_name="small", cx=.5, cy=.5, w=.1, h=.1, confirmed=True, uuid="u1"),
            box(class_name="big", cx=.5, cy=.5, w=.8, h=.8),
            box(class_name="dbg", cx=.2, cy=.2, w=.1, h=.2, debug=True,
                obb=[[.15, .1], [.25, .1], [.25, .3], [.15, .3]],
                mask_svg={"centerline": "M0 0Z"})]
    items = R.draw_items(regs)
    assert [i["hit"] for i in items] == [1, 2, 2, 0]               # largest first, the mask under its box
    small = items[-1]
    assert (small["shape"], small["tone"], small["label"]) == ("rect", "accent", "1")
    assert small["box"] == pytest.approx([.45, .45, .1, .1])
    big = items[0]
    assert (big["tone"], big["label"], big["dash"]) == ("warn", "2?", "dashed")
    mask, dbg = items[1], items[2]
    assert (mask["shape"], mask["group"], mask["fill_rule"], mask["d"]) == ("path", "mask", "evenodd", "M0 0Z")
    assert (dbg["shape"], dbg["tone"], dbg["label"], len(dbg["points"])) == ("polygon", "muted", "3D", 4)
    assert [i["hit"] for i in R.draw_items(regs, "stored")] == [0, 1, 2, 2]


def test_overlay_through_the_core_route(client, upload, svc):
    fn = upload(seed=9303)
    svc.set(fn, [box(class_name="cat", cx=.25, cy=.5, w=.5, h=.5, confirmed=True)])
    j = client.get(f"/api/overlay/{fn}").get_json()
    (b,) = [i for i in j["items"] if i["provider"] == "boxes"]
    assert b["hit"] == 0 and b["region"] == 0 and b["tone"] == "accent" and b["label"] == "1"
    assert b["box"] == pytest.approx([0, .25, .5, .5])
    assert {"name": "boxes", "label": "Boxes", "layer": 0} in j["providers"]
    assert client.get("/api/overlay/missing.png").status_code == 404



def test_label_lines_pure():
    classes = ["object"]
    regs = [box(class_name="cat", confirmed=True), box(class_name="dog", confirmed=False),
            box(class_name="bug", confirmed=True, debug=True), {"class_name": "nobox"}]
    assert L.add_classes(classes, ["cat"]) and not L.add_classes(classes, ["cat"])
    assert L.label_lines(regs, classes) == ["1 0.500000 0.500000 0.400000 0.800000\n"]


def test_yolo_label_file_follows_the_regions(host, upload, svc):
    fn = upload(seed=9304)
    txt = os.path.splitext(media_path(fn))[0] + ".txt"
    svc.set(fn, [box(class_name="boxes_t_zebra", confirmed=True), box(class_name="boxes_t_guess")])
    assert "boxes_t_zebra" in svc.classes() and "boxes_t_guess" not in svc.classes()
    cid = svc.classes().index("boxes_t_zebra")
    assert open(txt).read().split()[0] == str(cid)
    assert "boxes_t_zebra" in open(os.path.join(host.media_dir, "classes.txt")).read().split()
    svc.set(fn, [box(class_name="boxes_t_guess")])          # no confirmed box left
    assert not os.path.exists(txt)
    # a label file that fell behind (written while this module was off) is written again by
    # the file's next sidecar write, whatever field it changes
    svc.set(fn, [box(class_name="boxes_t_zebra", confirmed=True)])
    os.remove(txt)
    assert host.update_file(fn, set={"analysis": {"boxes_t": 1}})["success"]
    assert open(txt).read().split()[0] == str(cid)


def test_classes_saved_through_core_redirect(app, host, svc):
    svc.classes().append("boxes_t_redirect")
    try:
        app.save_classes()                                   # what detection routes call
        assert "boxes_t_redirect" in L.load_classes(host.media_dir)
    finally:
        svc.classes().remove("boxes_t_redirect")
        svc.save_classes()



def test_core_detection_classes_and_obb_go_through_the_module(app, host, svc, monkeypatch):
    """! @brief The core's detection code no longer edits the class list or settles oriented
    boxes itself: add_classes and the background pass redirect here, and with the module
    off the classes are left alone and an oriented detection keeps its angle."""
    try:
        app.add_classes(["boxes_t_add"])
        assert "boxes_t_add" in svc.classes() and "boxes_t_add" in L.load_classes(host.media_dir)
    finally:
        svc.classes().remove("boxes_t_add")
        svc.save_classes()
    broker = app.modules.broker
    hit = {"class_name": "ship", "cx": .5, "cy": .5, "w": .5, "h": .25, "angle": math.pi / 2, "conf": .9}
    monkeypatch.setattr(broker, "background_capabilities", lambda: ["detect.obb_t"])
    monkeypatch.setattr(broker, "request", lambda cap, role=None: lambda img, **k: [dict(hit)])
    monkeypatch.setattr(broker, "variant", lambda cap, role=None: {"classes": [], "conf": .25})
    img = np.zeros((32, 48, 3), "uint8")
    got = app._background_instances(img)
    assert len(got[0]["obb"]) == 4 and "angle" not in got[0]
    assert got[0]["w"] == pytest.approx(8 / 48, abs=1e-4)
    monkeypatch.delitem(host.services, "boxes")
    got = app._background_instances(img)
    assert "obb" not in got[0] and got[0]["angle"] == pytest.approx(math.pi / 2)
    app.add_classes(["boxes_t_off"])
    assert "boxes_t_off" not in svc.classes()


def test_service_add_remove_confirm(upload, svc):
    fn = upload(seed=9305)
    svc.set(fn, [box(class_name="a", cx=.2, cy=.2, w=.2, h=.2)])
    res = svc.add(fn, [box(class_name="object", cx=.21, cy=.2, w=.2, h=.2, uuid="dup"),
                       box(class_name="b", cx=.7, cy=.7, w=.2, h=.2)])
    assert res["success"] and res["added"] == 1
    regs = svc.get(fn)
    assert [r["class_name"] for r in regs] == ["a", "b"]
    assert svc.confirm(fn, [1])["confirmed"] == 1
    assert [r["confirmed"] for r in svc.get(fn)] == [False, True]
    assert svc.remove(fn, lambda r: r["class_name"] == "a")["removed"] == 1
    assert [r["class_name"] for r in svc.get(fn)] == ["b"]
    assert svc.remove(fn, [0])["removed"] == 1 and svc.get(fn) == []
    assert not svc.set("missing.png", [])["success"]


def test_feature_actions(host, upload, svc):
    """Like tagging and rating, the service's per-file operations are feature actions
    (on the core's annot.boxes permission), run as the requester."""
    fn = upload(seed=9307)
    api = host.feature_api("annot.boxes")
    assert api is not None
    assert {a["action"] for a in host.feature_actions_for("annot.boxes")} == \
        {"get", "set", "add", "remove", "confirm"}
    assert api.set(fn, [box(class_name="fa")])["success"]
    assert api.add(fn, [box(class_name="fb", cx=.8, cy=.8, w=.1, h=.1)])["added"] == 1
    assert api.confirm(fn)["confirmed"] == 2
    assert [r["class_name"] for r in api.get(fn)] == ["fa", "fb"]
    assert api.remove(fn, [0])["removed"] == 1 and [r["class_name"] for r in svc.get(fn)] == ["fb"]



def test_moved_routes(client, host, upload):
    fn = upload(seed=9306)
    host.update_file(fn, set={"regions": [box(class_name="m1"), box(class_name="m2", cx=.1, cy=.1,
                                                                    w=.1, h=.1)]})
    j = client.post("/api/confirm_all", json={"filename": fn}).get_json()
    assert j == {"success": True, "confirmed": 2}
    assert not client.post("/api/confirm_all", json={"filename": "nope.png"}).get_json()["success"]
    j = client.post("/api/review_boxes", json={"filename": fn, "decisions": [
        {"index": 1, "action": "deny"}, {"index": 0, "action": "rename", "name": "m0"}]}).get_json()
    assert (j["success"], j["accepted"], j["denied"], j["remaining_unconfirmed"]) == (True, 0, 1, 0)
    assert [r["class_name"] for r in read_meta(client, fn)["regions"]] == ["m0"]
    host.on("labels.pool", lambda: ["boxes_t_pool"])
    labels = client.get("/api/box_labels").get_json()
    assert labels["success"] and "boxes_t_pool" in labels["labels"] and "object" not in labels["labels"]



_IPTC = ('<Iptc4xmpExt:ImageRegion xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/">'
         '<rdf:Bag>{}</rdf:Bag></Iptc4xmpExt:ImageRegion>')


def _item(boundary, name=None, rid=None):
    b = "".join(f"<Iptc4xmpExt:{k}>{v}</Iptc4xmpExt:{k}>" for k, v in boundary.items())
    tail = f"<Iptc4xmpExt:rId>{rid}</Iptc4xmpExt:rId>" if rid else ""
    if name:
        tail += (f'<Iptc4xmpExt:Name><rdf:Alt><rdf:li xml:lang="x-default">{name}</rdf:li>'
                 "</rdf:Alt></Iptc4xmpExt:Name>")
    return ('<rdf:li rdf:parseType="Resource"><Iptc4xmpExt:RegionBoundary rdf:parseType="Resource">'
            f"{b}</Iptc4xmpExt:RegionBoundary>{tail}</rdf:li>")


def _inject_iptc(fn, items):
    """! @brief Put an iptcExt:ImageRegion list into a file's sidecar, as another program would."""
    side = os.path.splitext(media_path(fn))[0] + ".xmp"
    text = open(side, encoding="utf-8").read()
    i = text.index("</rdf:Description>")
    with open(side, "w", encoding="utf-8") as f:
        f.write(text[:i] + _IPTC.format("".join(items)) + text[i:])
    return side


def test_legacy_iptc_region_converted_by_a_regions_write(client, host, upload, svc):
    fn = upload(seed=9307)                                   # 48 x 32
    svc.set(fn, [box(class_name="mine", cx=.8, cy=.8, w=.1, h=.1, confirmed=True)])
    side = _inject_iptc(fn, [
        # pixels: 12,8 24x16 on 48 x 32 -> the middle quarter
        _item({"rbShape": "rectangle", "rbUnit": "pixel", "rbX": 12, "rbY": 8, "rbW": 24, "rbH": 16},
              name="Jill"),
        _item({"rbShape": "polygon", "rbUnit": "relative", "rbVertices":
               '<rdf:Seq><rdf:li rdf:parseType="Resource"><Iptc4xmpExt:rbX>.05</Iptc4xmpExt:rbX>'
               '<Iptc4xmpExt:rbY>.05</Iptc4xmpExt:rbY></rdf:li>'
               '<rdf:li rdf:parseType="Resource"><Iptc4xmpExt:rbX>.25</Iptc4xmpExt:rbX>'
               '<Iptc4xmpExt:rbY>.05</Iptc4xmpExt:rbY></rdf:li>'
               '<rdf:li rdf:parseType="Resource"><Iptc4xmpExt:rbX>.15</Iptc4xmpExt:rbX>'
               '<Iptc4xmpExt:rbY>.2</Iptc4xmpExt:rbY></rdf:li></rdf:Seq>'},
              name="kite", rid="unconfirmed"),
        # the same region as "mine": folded into it, not a second region
        _item({"rbShape": "rectangle", "rbUnit": "relative", "rbX": .75, "rbY": .75, "rbW": .1,
               "rbH": .1}, name="mine"),
    ])
    _drop_cache(host, fn)
    # read: the legacy regions show, after the file's own, in canonical order
    regs = read_meta(client, fn)["regions"]
    assert [(r["class_name"], r["confirmed"]) for r in regs] == \
        [("mine", True), ("Jill", True), ("kite", False)]
    jill, kite = regs[1], regs[2]
    assert (jill["cx"], jill["cy"], jill["w"], jill["h"]) == pytest.approx((.5, .5, .5, .5))
    assert (kite["cx"], kite["cy"], kite["w"], kite["h"]) == pytest.approx((.15, .125, .2, .15))
    # the overlay and the review indices see the same list
    assert sorted({i["hit"] for i in client.get(f"/api/overlay/{fn}").get_json()["items"]
                   if i["provider"] == "boxes"}) == [0, 1, 2]
    # a regions write converts (every item converted losslessly and is in the written
    # list): the sidecar holds the mwg-rs equivalent and no ImageRegion, nothing lost
    assert svc.add(fn, [box(class_name="new", cx=.1, cy=.9, w=.1, h=.1)])["success"]
    text = open(side, encoding="utf-8").read()
    assert "ImageRegion" not in text and "mwg-rs:Regions" in text
    after = svc.get(fn)
    assert [(r["class_name"], r["confirmed"]) for r in after] == \
        [("mine", True), ("Jill", True), ("kite", False), ("new", False)]
    for a, b in zip(after, regs):
        assert (a["cx"], a["cy"], a["w"], a["h"]) == pytest.approx((b["cx"], b["cy"], b["w"], b["h"]), abs=1e-5)
    assert [c for p in after[2]["polygon"] for c in p] == pytest.approx([.05, .05, .25, .05, .15, .2])
    # the indices stay where they were: review index 2 is still the kite
    j = client.post("/api/review_boxes", json={"filename": fn, "decisions": [
        {"index": 2, "action": "accept"}]}).get_json()
    assert j["success"] and j["accepted"] == 1 and j["remaining_unconfirmed"] == 1
    assert [(r["class_name"], r["confirmed"]) for r in svc.get(fn)] == \
        [("mine", True), ("Jill", True), ("kite", True), ("new", False)]


def test_dims_come_from_the_metadata_package(host, upload, svc):
    """! @brief The displayed size is the metadata package's (its dims provider: the files
    row, else a decode); this module neither registers a second one nor keeps a copy."""
    fn = upload(seed=9311)                                   # 48 x 32
    assert sidecar._dims[0] is not None
    assert svc.dims(media_path(fn)) == sidecar.image_dims(media_path(fn)) == (48, 32)
    assert svc.dims(media_path(fn) + ".missing.png") == (0, 0)



_FOREIGN_SIDECAR = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="XMP Core 4.4.0-Exiv2">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:mwg-rs="http://www.metadataworkinggroup.com/schemas/regions/"
    xmlns:stDim="http://ns.adobe.com/xap/1.0/sType/Dimensions#"
    xmlns:stArea="http://ns.adobe.com/xmp/sType/Area#"
    xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmlns:digiKam="http://www.digikam.org/ns/1.0/">
   <dc:subject><rdf:Bag><rdf:li>vacation</rdf:li></rdf:Bag></dc:subject>
   <digiKam:TagsList><rdf:Seq><rdf:li>People/Alice</rdf:li></rdf:Seq></digiKam:TagsList>
   <mwg-rs:Regions rdf:parseType="Resource">
    <mwg-rs:AppliedToDimensions stDim:w="800" stDim:h="600" stDim:unit="pixel"/>
    <mwg-rs:RegionList><rdf:Bag>
     <rdf:li><rdf:Description mwg-rs:Name="Alice" mwg-rs:Type="Face">
      <mwg-rs:Area stArea:x="0.3" stArea:y="0.4" stArea:w="0.2" stArea:h="0.3" stArea:unit="normalized"/>
     </rdf:Description></rdf:li>
    </rdf:Bag></mwg-rs:RegionList>
   </mwg-rs:Regions>
   <Iptc4xmpExt:ImageRegion><rdf:Bag>
    <rdf:li rdf:parseType="Resource">
     <Iptc4xmpExt:RegionBoundary rdf:parseType="Resource">
      <Iptc4xmpExt:rbShape>rectangle</Iptc4xmpExt:rbShape>
      <Iptc4xmpExt:rbUnit>pixel</Iptc4xmpExt:rbUnit>
      <Iptc4xmpExt:rbX>480</Iptc4xmpExt:rbX><Iptc4xmpExt:rbY>60</Iptc4xmpExt:rbY>
      <Iptc4xmpExt:rbW>160</Iptc4xmpExt:rbW><Iptc4xmpExt:rbH>120</Iptc4xmpExt:rbH>
     </Iptc4xmpExt:RegionBoundary>
     <Iptc4xmpExt:rId>dog1</Iptc4xmpExt:rId>
     <Iptc4xmpExt:Name><rdf:Alt><rdf:li xml:lang="x-default">Rex</rdf:li></rdf:Alt></Iptc4xmpExt:Name>
    </rdf:li>
   </rdf:Bag></Iptc4xmpExt:ImageRegion>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""


def test_foreign_sidecar_mwg_face_and_iptc_pixel_region(client, host, upload, svc, tmp_path):
    """! @brief A sidecar as digiKam-like tools write it: an MWG face and an IPTC Extension
    ImageRegion in pixels. Both read (with region_type); a regions write writes the IPTC
    one as mwg-rs too but keeps Iptc4xmpExt:ImageRegion, whose rId ("dog1") mwg-rs has no
    home for; reads fold the two copies into one. dc:subject and digiKam:TagsList are
    carried over."""
    pil = pytest.importorskip("PIL.Image")
    src = tmp_path / "foreign.png"
    pil.new("RGB", (800, 600), (90, 120, 150)).save(src)
    fn = upload.file(str(src), "foreign.png")
    side = os.path.splitext(media_path(fn))[0] + ".xmp"
    with open(side, "w", encoding="utf-8") as f:
        f.write(_FOREIGN_SIDECAR)
    _drop_cache(host, fn)

    regs = read_meta(client, fn)["regions"]
    assert len(regs) == 2
    face, rex = regs
    assert face["region_type"] == "Face" and face["confirmed"]
    assert "Alice" in (face["class_name"], face.get("region_name"))
    # MWG areas are centre form already
    assert (face["cx"], face["cy"], face["w"], face["h"]) == pytest.approx((.3, .4, .2, .3))
    assert rex["class_name"] == "Rex" and rex["region_type"] == "Rex" and rex["confirmed"]
    # pixels over the 800 x 600 picture
    assert (rex["cx"], rex["cy"], rex["w"], rex["h"]) == pytest.approx((.7, .2, .2, .2))

    assert svc.add(fn, [box(class_name="new", cx=.1, cy=.9, w=.1, h=.1)])["success"]
    text = open(side, encoding="utf-8").read()
    assert "ImageRegion" in text and "dog1" in text
    assert "mwg-rs:Regions" in text
    assert "vacation" in text and "People/Alice" in text
    after = svc.get(fn)
    assert [r["class_name"] for r in after] == [face["class_name"], "Rex", "new"]
    assert [r.get("region_type") for r in after[:2]] == ["Face", "Rex"]
    for a, b in zip(after, regs):
        assert (a["cx"], a["cy"], a["w"], a["h"]) == \
            pytest.approx((b["cx"], b["cy"], b["w"], b["h"]), abs=1e-5)
    # a second read of the rewritten sidecar is the same list
    _drop_cache(host, fn)
    assert [r["class_name"] for r in read_meta(client, fn)["regions"]] == \
        [face["class_name"], "Rex", "new"]


def test_core_bulk_box_adds_through_the_service(app, client, upload, svc, fake_model, monkeypatch):
    """! @brief /api/bulk_box hands what it found to the service: a box over an existing
    region fills it instead of being added twice. With the module off the route refuses
    and the core redirect writes nothing."""
    fn = upload(seed=9311)
    svc.set(fn, [box(class_name="a", cx=.2, cy=.2, w=.2, h=.2)])
    found = [{"class_name": "object", "cx": .21, "cy": .2, "w": .2, "h": .2},
             {"class_name": "boxes_t_bulk", "cx": .7, "cy": .7, "w": .2, "h": .2}]
    fake_model("detect", lambda img, **k: [dict(b) for b in found])
    try:
        d = client.post("/api/bulk_box", json={"filenames": [fn]}).get_json()
        assert d["success"] and d["boxed"] == 1, d
        assert [r["class_name"] for r in svc.get(fn)] == ["a", "boxes_t_bulk"]
        assert "boxes_t_bulk" in svc.classes()
    finally:
        if "boxes_t_bulk" in svc.classes():
            svc.classes().remove("boxes_t_bulk")
            svc.save_classes()
    monkeypatch.delitem(app.module_host.services, "boxes")
    d = client.post("/api/bulk_box", json={"filenames": [fn]}).get_json()
    assert not d["success"] and d["error"]
    fp = app.get_safe_path(app.MEDIA_DIR, fn)
    assert app.add_regions(fp, [box(class_name="c", cx=.5, cy=.5)]) is False
    assert [r["class_name"] for r in app.read_metadata(fp)["regions"]] == ["a", "boxes_t_bulk"]
