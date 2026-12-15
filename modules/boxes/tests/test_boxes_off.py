"""! @file
@brief The app with the boxes module off: no boxes service, routes, feature actions or
overlay provider (the core overlay draws no box); regions are still read and written
through core update_file (the metadata package's sidecar writer with no regions policy:
only a region in exactly the place of an earlier source's is folded), an oriented box
keeps its angle unsettled (cim:Angle), no YOLO label file is written, core save_classes
is a no-op and the core hands out no region merger. See README.md, "With the module off"."""
from cimtest import run_app

# What the app process with the module off reports (one RESULT line of JSON).
_OFF_SCRIPT = '''
    import io, json, os
    import manager
    manager.state["auth"]["enabled"] = False
    from cimtest import png_bytes
    h, c, out = manager.module_host, manager.app.test_client(), {}
    out["service"] = h.get_service("boxes") is not None
    out["actions"] = sorted(h.feature_actions.get("annot.boxes", {}))
    out["routes"] = [c.post("/api/review_boxes", json={}).status_code,
                     c.post("/api/confirm_all", json={}).status_code,
                     c.get("/api/box_labels").status_code,
                     c.get("/api/boxes/overlay/x.png").status_code]
    out["overlay"] = c.post("/api/overlay", json={"context": {"regions": [
        {"class_name": "cat", "cx": .5, "cy": .5, "w": .4, "h": .4}]}}).get_json()["items"]
    out["services"] = [s["name"] for s in c.get("/api/module_ui").get_json()["client_services"]]
    out["providers"] = sorted(h.overlays)
    r = c.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=78)), "off.png"), "mode": "sync"},
               content_type="multipart/form-data")
    rel = r.get_json()["filename"]
    b = {"class_name": "cat", "cx": .5, "cy": .5, "w": .4, "h": .4, "confirmed": False}
    out["write"] = manager.update_file(rel, set={"regions": [b, dict(b, class_name="dog", cx=.2)]})["success"]
    fp = manager.get_safe_path(manager.MEDIA_DIR, rel)
    out["read"] = [r["class_name"] for r in manager.read_metadata(fp)["regions"]]
    out["core_merge"] = hasattr(h.core, "merge_regions")
    ship = {"class_name": "ship", "cx": .5, "cy": .5, "w": .4, "h": .1, "angle": .7, "confirmed": True}
    manager.update_file(rel, set={"regions": manager.read_metadata(fp)["regions"] + [ship]})
    got = manager.read_metadata(fp)["regions"]
    out["obb"] = len(got[-1].get("obb") or [])
    out["angle"] = got[-1].get("angle")
    out["labels"] = os.path.exists(os.path.splitext(fp)[0] + ".txt")
    h.core.save_classes()
    out["page"] = c.get("/").status_code
    print("RESULT " + json.dumps(out))
'''


def test_app_with_the_module_off(tmp_path):
    out = run_app(_OFF_SCRIPT, tmp_path / "work", off=("boxes",))
    assert out["service"] is False and out["actions"] == []
    assert out["routes"] == [404, 404, 404, 404]
    assert out["write"] is True and out["read"] == ["cat", "dog"]
    assert out["overlay"] == [] and "region_review" not in out["services"]
    assert "boxes" not in out["providers"]
    assert out["core_merge"] is False
    assert out["obb"] == 0 and out["angle"] == .7   # the rotation is kept, settled once boxes is on
    assert out["labels"] is False          # YOLO label files are not kept with the module off
    assert out["page"] == 200
