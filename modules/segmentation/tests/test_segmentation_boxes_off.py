"""! @file
@brief Segmentation with the boxes module off: the module still loads (it loads after
boxes, it does not require it), the Segment route, the bulk route and the "segment"
action target store their masks in the metadata package's `masks` field (cim:Masks)
instead of regions, the masks overlay provider draws them, and a later app with the
boxes module on adopts them into regions and releases the field (README, "With the
boxes module off")."""
from cimtest import run_app

# The fake segmenter both scripts register: a person and a dog.
_FAKE = '''
    def fake(img, *a, **k):
        return [{"class_name": "person", "mask": [(.3, .15), (.7, .15), (.7, .95), (.3, .95)], "conf": .9},
                {"class_name": "dog", "mask": [(.05, .05), (.15, .05), (.15, .15)], "conf": .8}]
    b = manager.module_host.broker
    b.provide("segment", "cim_test_fake", loader=lambda: fake, available=lambda: True,
              module_id="tests", label="test fake")
    b._selection["segment"] = "cim_test_fake"
    from modules.capabilities import capabilities
    capabilities.capability_denials = lambda: {}
'''

_OFF_SCRIPT = '''
    import io, json, os
    import manager
    manager.state["auth"]["enabled"] = False
    from cimtest import png_bytes
    h, c, out = manager.module_host, manager.app.test_client(), {}
''' + _FAKE + '''
    out["loaded"] = [h.core.module_loaded("segmentation"), h.get_service("boxes") is None]
    r = c.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=91)), "seg_off.png"), "mode": "sync"},
               content_type="multipart/form-data")
    rel = r.get_json()["filename"]
    fp = manager.get_safe_path(manager.MEDIA_DIR, rel)
    masks = lambda: h.get_service("metadata").read(rel, ["masks"])["masks"] or []
    j = c.post("/api/segment", json={"filename": rel, "classes": []}).get_json()
    out["route"] = [j.get("success"), j.get("regions"), j.get("masks")]
    out["masks"] = sorted(m["class_name"] for m in masks())
    out["mask_fields"] = sorted(masks()[0])
    c.post("/api/segment", json={"filename": rel, "classes": []})
    out["rerun"] = len(masks())
    j = c.post("/api/bulk_segment", json={"filenames": [rel], "classes": ["dog"]}).get_json()
    out["bulk"] = [j["success"], j["segmented"], len(masks())]
    img = manager.read_jxl(fp)
    new = h.action_targets["segment"](fp, manager._to_bgr(img), manager.read_metadata(fp), {"prompt": "dog"})
    out["action"] = [len(new), len(masks())]
    out["regions"] = manager.read_metadata(fp)["regions"]
    items = c.get("/api/overlay/" + rel).get_json()["items"]
    out["overlay"] = sorted((i["shape"], i.get("group"), i.get("provider")) for i in items)
    with open(os.path.splitext(fp)[0] + ".xmp") as f:
        out["in_sidecar"] = "Masks" in f.read()
    out["rel"] = rel
    print("RESULT " + json.dumps(out))
'''

_ON_SCRIPT = '''
    import json
    import manager
    h = manager.module_host
    bx = h.get_service("boxes")
    rel = REL
    fp = manager.get_safe_path(manager.MEDIA_DIR, rel)
    out = {"files": bx.adopt_all_masks()}
    regs = manager.read_metadata(fp)["regions"]
    out["regions"] = sorted((r["class_name"], bool(r.get("mask_svg")), r["confirmed"]) for r in regs)
    out["left"] = h.get_service("metadata").read(rel, ["masks"])["masks"]
    out["again"] = bx.adopt_masks(rel)
    print("RESULT " + json.dumps(out))
'''


def test_masks_without_boxes_and_adopted_once_boxes_is_on(tmp_path):
    work = tmp_path / "work"
    out = run_app(_OFF_SCRIPT, work, off=("boxes",))
    assert out["loaded"] == [True, True]
    assert out["route"] == [True, [], 2]
    assert out["masks"] == ["dog", "person"]
    assert {"class_name", "cx", "cy", "w", "h", "mask_svg"} <= set(out["mask_fields"])
    assert out["rerun"] == 2, "a re-run replaces the classes it found, no copies"
    assert out["bulk"] == [True, 1, 2]
    assert out["action"][0] >= 1 and out["action"][1] == 2
    assert out["regions"] == [], "no region is written while the boxes module is off"
    assert out["overlay"] == [["path", "mask", "masks"]] * 2
    assert out["in_sidecar"]
    on = run_app(_ON_SCRIPT.replace("REL", repr(out["rel"])), work)
    assert on["files"] == 1
    assert on["regions"] == [["dog", True, False], ["person", True, False]]
    assert on["left"] is None, "the field is released once every mask is a region"
    assert on["again"] == {"adopted": 0, "released": False}
