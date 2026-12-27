"""! @file
@brief A box change that did not reach the file is never reported as done."""
import pytest

from cimtest import box


@pytest.fixture
def svc(host):
    s = host.get_service("boxes")
    if s is None:
        pytest.skip("the boxes module is off")
    return s


@pytest.fixture
def broken(host, upload, monkeypatch):
    """! @brief A file with two unconfirmed boxes whose writes fail from now on."""
    fn = upload(seed=9320)
    host.update_file(fn, set={"regions": [box(class_name="a", confirmed=False),
                                          box(class_name="b", confirmed=False, cx=.1, cy=.1, w=.1, h=.1)]})
    monkeypatch.setattr(host, "update_file", lambda *a, **k: {"success": False, "changed": [], "error": "disk full"})
    return fn


def test_the_routes_report_a_failed_write(client, broken):
    j = client.post("/api/confirm_all", json={"filename": broken}).get_json()
    assert j == {"success": False, "confirmed": 0, "error": "disk full"}
    j = client.post("/api/review_boxes", json={"filename": broken, "decisions": [
        {"index": 0, "action": "accept"}, {"index": 1, "action": "deny"}]}).get_json()
    assert j == {"success": False, "accepted": 0, "denied": 0, "remaining_unconfirmed": 2, "error": "disk full"}


def test_the_service_counts_nothing_after_a_failed_write(svc, broken):
    for res, key in ((svc.add(broken, [box(class_name="c", cx=.9, cy=.9, w=.1, h=.1)]), "added"),
                     (svc.remove(broken, [0]), "removed"), (svc.confirm(broken), "confirmed")):
        assert not res["success"] and res[key] == 0 and res["error"] == "disk full"
        assert [r["class_name"] for r in res["regions"]] == ["a", "b"]


def test_a_box_the_file_does_not_have_refuses_the_change(client, svc, host, upload):
    fn = upload(seed=9321)
    host.update_file(fn, set={"regions": [box(class_name="a", confirmed=False)]})
    j = client.post("/api/review_boxes", json={"filename": fn, "decisions": [
        {"index": 0, "action": "accept"}, {"index": 4, "action": "deny"}]}).get_json()
    assert not j["success"] and j["error"]
    assert not svc.remove(fn, [3])["success"] and not svc.confirm(fn, [-1])["success"]
    assert [(r["class_name"], r["confirmed"]) for r in svc.get(fn)] == [("a", False)]
