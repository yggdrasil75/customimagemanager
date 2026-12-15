"""! @file
@brief The boxes module's "contain" duplicate rule (same_object / split_duplicates, the
service's same_object / duplicates): what the trainer drops as your double-tagged boxes."""
import pytest

from modules.boxes import regions as R


def b(cls, cx, cy, w, h, **k):
    return {"class_name": cls, "cx": cx, "cy": cy, "w": w, "h": h, **k}


def test_same_object_by_iou_or_containment_and_class():
    assert R.same_object(b("A", .5, .5, .2, .2), b(" A ", .51, .5, .2, .2))        # IoU, class trimmed
    assert R.same_object(b("A", .5, .5, .2, .2), b("A", .505, .5, .24, .24))       # a bigger re-draw
    assert R.same_object(b("A", .5, .5, .4, .4), b("A", .45, .45, .12, .12))       # inside: low IoU, contained
    assert not R.same_object(b("A", .5, .5, .2, .2), b("B", .5, .5, .2, .2))       # another class
    assert not R.same_object(b("A", .2, .2, .1, .1), b("A", .8, .8, .1, .1))       # apart
    assert not R.same_object(b("A", .5, .5, .2, .2), b("A", .6, .5, .2, .2))       # half over: two objects


def test_split_duplicates_keeps_the_first_of_each_object():
    regions = [b("A", .5, .5, .2, .2), b("B", .5, .5, .2, .2), b("A", .5, .5, .18, .18),
               {"class_name": "A"}]
    kept, dups = R.split_duplicates(regions)
    assert [k["class_name"] for k in kept] == ["A", "B", "A"] and kept[2] == {"class_name": "A"}
    assert dups == [regions[2]]
    assert R.split_duplicates([]) == ([], [])
    with pytest.raises(ValueError):
        R.split_duplicates(regions, rule="nope")


def test_service_offers_the_rule(host):
    bx = host.get_service("boxes")
    if bx is None:
        pytest.skip("boxes module off")
    kept, dups = bx.duplicates([b("A", .5, .5, .2, .2), b("A", .505, .5, .24, .24)])
    assert len(kept) == 1 and len(dups) == 1
    assert bx.same_object(b("A", .5, .5, .2, .2), b("A", .5, .5, .2, .2))
