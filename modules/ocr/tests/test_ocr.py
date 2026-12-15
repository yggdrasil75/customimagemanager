"""! @file
@brief OCR module: /api/ocr through the picked provider."""
import pytest
from cimtest import post_json, picked_model, picked_name, expected, text_matches


def test_api_ocr_with_fake(client, upload, fake_model):
    fake_model("ocr", lambda img, *a, **k: {"text": "", "lines": [
        {"text": "hello", "conf": .9, "cx": .3, "cy": .2, "w": .2, "h": .05},
        {"text": "world", "conf": .8, "cx": .6, "cy": .2, "w": .2, "h": .05}]})
    fn = upload(seed=401)
    j = client.post("/api/ocr", json={"filename": fn}).get_json()
    assert j["success"] and j["text"] == "hello world", "text falls back to the joined lines"
    assert len(j["lines"]) == 2 and j["engine"] == "cim_test_fake"


def test_provider_error_becomes_note(client, upload, fake_model):
    def boom(img, *a, **k):
        raise RuntimeError("engine down")
    fake_model("ocr", boom)
    fn = upload(seed=402)
    j = client.post("/api/ocr", json={"filename": fn}).get_json()
    assert j["success"] and j["lines"] == [] and "engine down" in j["note"]


def test_line_helper_clamps_and_normalises(host):
    line = host.get_service("ocr")["line"]
    ln = line(" hi ", 0.91234, -10, 5, 110, 25, 100, 50)
    assert ln["text"] == "hi" and ln["conf"] == 0.912
    assert ln["cx"] == 0.5 and ln["w"] == 1.0 and ln["cy"] == 0.3


def test_missing_file(client):
    assert client.post("/api/ocr", json={"filename": "nope.jxl"}).get_json()["success"] is False


def test_real_ocr_reads_document(client, upload, app):
    picked_model(app, "ocr")
    fn = upload.media("text_document.jpg")
    j = post_json(client, "/api/ocr", {"filename": fn})
    assert j["success"] and j["text"].strip(), f"{picked_name(app, 'ocr')} read nothing: {j}"
    want = expected("text_document.jpg")
    if want:
        ok, detail = text_matches(want, j["text"])
        assert ok, (f"{picked_name(app, 'ocr')}: {detail}; "
                    f"read: {' '.join(j['text'].split())[:300]}")

def _ocr_lines(img, *a, **k):
    return {"text": "", "lines": [{"text": "hello", "conf": .9, "cx": .3, "cy": .2, "w": .2, "h": .05}]}


def test_action_target_adds_lines_through_boxes_once(host, upload, fake_model, app, monkeypatch):
    """! @brief The ocr action target stores its lines as regions through the boxes service,
    so a re-run folds into the regions it made instead of piling up copies; with the boxes
    module off it stores no regions but the description and the "text" tag suggestion."""
    fake_model("ocr", _ocr_lines)
    fn = upload(seed=403, name="ocr_boxes_on.png")
    fp = app.get_safe_path(app.MEDIA_DIR, fn)
    act = host.action_targets["ocr"]
    for _ in range(2):
        act(fp, app._to_bgr(app.read_jxl(fp)), app.read_metadata(fp), {})
    assert [r["class_name"] for r in app.read_metadata(fp)["regions"]] == ["text: hello"]
    fn2 = upload(seed=404, name="ocr_boxes_off.png")
    fp2 = app.get_safe_path(app.MEDIA_DIR, fn2)
    monkeypatch.delitem(host.services, "boxes")
    assert act(fp2, app._to_bgr(app.read_jxl(fp2)), app.read_metadata(fp2), {}) == []
    assert app.read_metadata(fp2)["regions"] == []
    assert "Detected text: hello" in host.get_service("metadata").description.read(fn2)
    assert {"tag": "general:text", "confirmed": False} in host.get_service("tagging").get(fn2)
    assert {"tag": "general:text", "confirmed": False} not in host.get_service("tagging").get(fn)
