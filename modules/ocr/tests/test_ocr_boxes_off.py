"""! @file
@brief OCR with the boxes module off: /api/ocr hands the editor no regions but the
description and the "text" tag suggestion, and the "ocr" action target appends the
text to the description and adds the tag through the tagging service; only the
per-line regions are skipped."""
from cimtest import run_app

_OFF_SCRIPT = '''
    import io, json
    import manager
    manager.state["auth"]["enabled"] = False
    from cimtest import png_bytes
    from modules.capabilities import capabilities
    capabilities.capability_denials = lambda: {}
    h, c, out = manager.module_host, manager.app.test_client(), {}

    def fake(img, *a, **k):
        return {"text": "", "lines": [{"text": "hello", "conf": .9, "cx": .3, "cy": .2, "w": .2, "h": .05}]}
    b = h.broker
    b.provide("ocr", "cim_test_fake", loader=lambda: fake, available=lambda: True,
              module_id="tests", label="test fake")
    b._selection["ocr"] = "cim_test_fake"
    out["loaded"] = [h.core.module_loaded("ocr"), h.get_service("boxes") is None]
    r = c.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=92)), "ocr_off.png"), "mode": "sync"},
               content_type="multipart/form-data")
    rel = r.get_json()["filename"]
    fp = manager.get_safe_path(manager.MEDIA_DIR, rel)
    j = c.post("/api/ocr", json={"filename": rel}).get_json()
    out["route"] = {k: j.get(k) for k in ("success", "text", "regions", "tags", "description")}
    h.action_targets["ocr"](fp, manager._to_bgr(manager.read_jxl(fp)), manager.read_metadata(fp), {})
    out["description"] = h.get_service("metadata").description.read(rel)
    out["tags"] = h.get_service("tagging").get(rel)
    out["regions"] = manager.read_metadata(fp)["regions"]
    print("RESULT " + json.dumps(out))
'''


def test_text_and_tag_without_boxes(tmp_path):
    out = run_app(_OFF_SCRIPT, tmp_path / "work", off=("boxes",))
    assert out["loaded"] == [True, True]
    assert out["route"] == {"success": True, "text": "hello", "regions": [], "tags": ["text"],
                            "description": "Detected text: hello"}
    assert "Detected text: hello" in out["description"]
    assert out["tags"] == [{"tag": "general:text", "confirmed": False}]
    assert out["regions"] == []
