"""! @file
@brief The people module reads tags only through the tagging module: the skip-tag
check, a person's tag suggestions and the person pipeline's names from people: tags."""
import os
import shutil

import pytest
from PIL import Image

from modules.people import people_core as pc
from modules.people import person_pipeline as pp

FOLDER = "people_tags_test"


@pytest.fixture
def jpeg(app, host):
    """! @brief make(name) -> rel: a small indexed JPEG (no upload, so no encoder needed)."""
    made = []
    os.makedirs(os.path.join(app.MEDIA_DIR, FOLDER), exist_ok=True)

    def make(name):
        rel = f"{FOLDER}/{name}"
        Image.new("RGB", (16, 12), (len(name) * 9 % 255, 20, 20)).save(os.path.join(app.MEDIA_DIR, rel), "JPEG")
        made.append(rel)
        host.core.index_file(rel, force=True)
        return rel
    yield make
    for rel in made:
        app._purge_file_everywhere(rel)
    shutil.rmtree(os.path.join(app.MEDIA_DIR, FOLDER), ignore_errors=True)


def test_skip_tags_come_from_tagging(app, host, jpeg, monkeypatch):
    rel = jpeg("skip.jpg")
    tg = host.get_service("tagging")
    assert tg.add(rel, ["anime"])["success"] and tg.add(rel, ["character:reimu"], confirmed=False)["success"]
    monkeypatch.setitem(app.state, "face_skip_tags", "Anime, illustration")
    assert pc._skip_scan_reason(rel) == "tag:anime"
    monkeypatch.setitem(app.state, "face_skip_tags", "character:reimu")
    assert pc._skip_scan_reason(rel) == "tag:character:reimu"         # suggestions count too
    monkeypatch.delitem(host.services, "tagging")
    assert pc._skip_scan_reason(rel) == ""                            # tagging off: no tags, no error


def test_person_tag_suggestions_and_pipeline_names(host, jpeg, monkeypatch):
    a, b = jpeg("p1.jpg"), jpeg("p2.jpg")
    tg = host.get_service("tagging")
    tg.set(a, ["beach", "people:Jill Smith"])
    tg.set(b, ["beach", "location:usa|nc"])
    tg.add(b, ["sunset"], confirmed=False)
    monkeypatch.setattr(pc, "_person_rel_paths", lambda cid: [a, b])
    counts, total = pc._person_tag_frequency(7)
    by = {c["tag"]: c["count"] for c in counts}
    assert total == 2 and by["beach"] == 2 and by["sunset"] == 1 and by["people:Jill Smith"] == 1
    assert counts[0]["tag"] == "beach"
    assert ("people", "Jill Smith") in pp._tag_leaves(a) and ("location", "nc") in pp._tag_leaves(b)
    monkeypatch.delitem(host.services, "tagging")
    assert pp._tag_leaves(a) == []
