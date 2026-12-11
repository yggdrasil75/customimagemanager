"""! @file
@brief metasrc hub: candidate merging, how sources hand back tags (a list, or
{namespace: [...]}) and a fake photo source through search -> apply, its tags landing
in the tagging module (namespaced) and skipped while tagging is off."""
import os
import shutil

import pytest
from PIL import Image
from cimtest import post_json

from modules.metasrc.module import apply_tags, merge_fields, tag_groups, union_tags

FOLDER = "metasrc_test"


def test_merge_fields_fill_vs_overwrite():
    cur = {"title": "old", "album": ""}
    assert merge_fields("music", cur, {"title": "new", "album": "x", "year": ""}, False) == {"album": "x"}
    assert merge_fields("music", cur, {"title": "new"}, True) == {"title": "new"}
    # tags always pass (tagging adds them: a union), whatever the kind
    assert merge_fields("photo", cur, {"tags": ["a", "b"]}, False) == {"tags": ["a", "b"]}
    assert merge_fields("music", cur, {"tags": {"genre": ["rock"]}}, False) == {"tags": {"genre": ["rock"]}}
    assert merge_fields("photo", cur, {"tags": [], "description": ""}, False) == {}


def test_tag_groups_and_union():
    assert tag_groups(None) == [] and tag_groups([]) == [] and tag_groups({"genre": []}) == []
    assert tag_groups(["a", " ", "character:x"]) == [(None, ["a", "character:x"])]
    assert tag_groups({"character": ["reimu"], "general": "1girl"}) == \
        [("character", ["reimu"]), ("general", ["1girl"])]
    assert union_tags(["a", "b"], ["b", "c"]) == ["a", "b", "c"]
    assert union_tags(["a"], {"genre": ["rock"]}) == {"general": ["a"], "genre": ["rock"]}
    assert union_tags({"genre": ["rock"]}, {"genre": ["rock", "pop"]}) == {"genre": ["rock", "pop"]}


class _Tagger:
    """! @brief A stand-in for the tagging service / feature: records each add."""

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def add(self, rel, tags, ns=None, confirmed=True):
        self.calls.append((rel, list(tags), ns, confirmed))
        return {"success": not self.fail, "error": "nope"} if self.fail else {"success": True}


def test_apply_tags_one_add_per_namespace():
    assert apply_tags(None, "a.jpg", ["x"]) is None
    t = _Tagger()
    assert apply_tags(t, "a.jpg", []) is None and not t.calls
    res = apply_tags(t, "a.jpg", {"character": ["reimu"], "general": ["1girl"]})
    assert res == {"success": True, "tags": ["character:reimu", "general:1girl"]}
    assert t.calls == [("a.jpg", ["reimu"], "character", True), ("a.jpg", ["1girl"], "general", True)]
    t = _Tagger()
    assert apply_tags(t, "a.jpg", ["x"], confirmed=False)["tags"] == ["x"]
    assert t.calls == [("a.jpg", ["x"], None, False)]
    res = apply_tags(_Tagger(fail=True), "a.jpg", ["x"])
    assert not res["success"] and res["error"] == "nope" and res["tags"] == []


@pytest.fixture
def jpeg(app, host):
    """! @brief make(name) -> rel: a small indexed JPEG (no upload: no encoder needed)."""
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


@pytest.fixture
def fake_source(host):
    """! @brief A photo source whose candidate carries namespaced tags (search) plus a
    plain list (detail)."""
    reg = host.get_service("metasrc")
    seen = {}
    reg.register({"id": "_fake", "label": "Fake", "kind": "photo", "priority": 99,
                  "search": lambda q: seen.update(q) or [
                      {"id": 1, "title": "hit", "subtitle": "", "thumb": None,
                       "fields": {"tags": {"character": ["hakurei reimu"], "general": ["from lookup"]},
                                  "description": "found"}}],
                  "detail": lambda i: {"tags": ["detail tag"]}})
    yield seen
    reg._sources.pop("_fake", None)


def _apply(client, rel):
    j = post_json(client, "/api/metasrc/search", {"kind": "photo", "rel_path": rel, "source": "_fake"})
    assert j["success"] and j["candidates"][0]["source"] == "_fake"
    c = j["candidates"][0]
    return post_json(client, "/api/metasrc/apply", {"kind": "photo", "rel_path": rel, "source": "_fake",
                                                    "id": c["id"], "fields": c["fields"]})


def test_fake_source_roundtrip(client, host, jpeg, fake_source):
    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    rel = jpeg("lookup.jpg")
    j = _apply(client, rel)
    assert len(fake_source["md5"]) == 32 and fake_source["abs_path"]
    assert j["success"] and set(j["written"]) == {"tags", "description"}, j
    have = {t["tag"]: t["confirmed"] for t in tg.get(rel)}
    assert have == {"character:hakurei reimu": True, "general:from lookup": True, "general:detail tag": True}
    assert host.core.read_metadata(os.path.join(host.media_dir, rel)).get("description") == "found"
    assert any(s["id"] == "_fake" for s in client.get("/api/metasrc/sources").get_json()["sources"]["photo"])


def test_tags_are_skipped_while_tagging_is_off(client, host, jpeg, fake_source, monkeypatch):
    real = host.feature_api
    monkeypatch.setattr(host, "feature_api", lambda key: None if key == "tagging" else real(key))
    rel = jpeg("no_tagging.jpg")
    j = _apply(client, rel)
    assert j["success"] and set(j["written"]) == {"description"}, j
    tg = host.get_service("tagging")
    if tg is not None:
        assert tg.get(rel) == []
