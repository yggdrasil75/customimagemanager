"""! @file
@brief The keyword contract for audio files (SPEC_tagging section 1): applies by
extension; read merges the keyword slot with the sidecar's dc:subject and takes the
tree / hierarchies from the sidecar; write sends tree / hierarchies to the sidecar and
keywords to both the keyword slot (update_file, the "audio" container) and the
sidecar. The sidecar half is the metadata service's keywords object, stubbed here."""
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from modules.music_metadata import audio_tags as at

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


class _Sidecar:
    """! @brief A stand-in for metadata.keywords: remembers what was written per rel."""

    def __init__(self):
        self.store, self.calls = {}, []

    def read_sidecar(self, rel):
        return dict(self.store.get(rel) or {"tree": [], "has_tree": False, "keywords": [],
                                              "hierarchies": []})

    def write_sidecar(self, rel, tree=None, keywords=None, hierarchies=None):
        self.calls.append({"rel": rel, "tree": tree, "keywords": keywords, "hierarchies": hierarchies})
        cur = self.read_sidecar(rel)
        if tree is not None:
            cur.update(tree=list(tree), has_tree=bool(tree))
        if keywords is not None:
            cur["keywords"] = list(keywords)
        if hierarchies is not None:
            cur["hierarchies"] = [list(h) for h in hierarchies]
        self.store[rel] = cur
        return {"success": True, "changed": ["xmp:mwg-kw:Keywords"] if tree is not None else ["xmp:dc:subject"]}


@pytest.fixture
def kw(host, monkeypatch):
    """! @brief (keywords object, sidecar stub) with the stub on the metadata service."""
    svc = host.get_service("music_metadata")
    assert svc is not None, "music_metadata service missing"
    side = _Sidecar()
    monkeypatch.setattr(host.get_service("metadata"), "keywords", side, raising=False)
    return svc.keywords, side


@pytest.fixture
def song(app, host):
    rel = "cimtest_kw/kw_song.mp3"
    ap = os.path.join(app.MEDIA_DIR, rel)
    os.makedirs(os.path.dirname(ap), exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1", ap], check=True)
    yield rel, ap
    host.emit("file.deleted", rel_path=rel)      # listeners (the music index) drop their rows
    shutil.rmtree(os.path.dirname(ap), ignore_errors=True)


def test_applies_by_extension(kw):
    k, _side = kw
    assert k.applies("x/a.mp3") and k.applies("/abs/b.FLAC") and k.applies("c.m4a")
    assert not k.applies("x/a.jpg") and not k.applies("x/a.epub")


def test_read_merges_slot_and_sidecar(kw, song):
    k, side = kw
    rel, ap = song
    assert at.write_audio_metadata(ap, {"keywords": ["Rock", "?maybe"]})
    side.store[rel] = {"tree": [{"path": ["genre", "rock"], "applied": True}], "has_tree": True,
                       "keywords": ["rock", "Live"], "hierarchies": [["a", "b"]]}
    got = k.read(rel)
    assert got == {"tree": [{"path": ["genre", "rock"], "applied": True}], "has_tree": True,
                   "keywords": ["Rock", "?maybe", "Live"], "hierarchies": [["a", "b"]]}
    assert k.read(os.path.abspath(ap)) == got, "an absolute path is accepted too"


def test_read_without_sidecar_api(host, monkeypatch, song):
    """The sidecar half missing (no metadata.keywords): the slot alone, never an error."""
    monkeypatch.setattr(host.get_service("metadata"), "keywords", None, raising=False)
    rel, ap = song
    assert at.write_audio_metadata(ap, {"keywords": ["one"]})
    got = host.get_service("music_metadata").keywords.read(rel)
    assert got == {"tree": [], "has_tree": False, "keywords": ["one"], "hierarchies": []}


def test_write_routes_each_store(kw, song, host):
    k, side = kw
    rel, ap = song
    heard = []
    host.get_service("music_metadata").on_written(lambda r, a, f, w: heard.append((r, f, w)))
    tree = [{"path": ["general", "cat"], "applied": True}]
    res = k.write(rel, tree=tree, keywords=["cat", "?dog"])
    assert res["success"] and res["changed"], res
    assert at.read_keywords(ap) == ["cat", "?dog"], "keywords are in the file's own slot"
    assert side.calls[-1] == {"rel": rel, "tree": tree, "keywords": ["cat", "?dog"], "hierarchies": None}
    assert any(c.startswith("audio:") for c in res["changed"]), "the slot went through update_file"
    assert heard and heard[-1] == (rel, {"keywords": ["cat", "?dog"]}, True)

    # hierarchies only: the slot is left alone
    res = k.write(rel, hierarchies=[["x", "y"]])
    assert res["success"], res
    assert side.calls[-1] == {"rel": rel, "tree": None, "keywords": None, "hierarchies": [["x", "y"]]}
    assert at.read_keywords(ap) == ["cat", "?dog"]

    # [] clears the slot and the sidecar's copy
    res = k.write(rel, keywords=[])
    assert res["success"], res
    assert at.read_keywords(ap) == [] and side.store[rel]["keywords"] == []
    assert k.read(rel)["keywords"] == []

    # nothing asked, nothing written
    n = len(side.calls)
    assert k.write(rel) == {"success": True, "changed": []}
    assert len(side.calls) == n


def test_write_reports_a_missing_file(kw):
    k, _side = kw
    res = k.write("cimtest_kw/none.mp3", keywords=["a"])
    assert not res["success"] and res["error"]


def test_writer_passes_fields_to_listeners(host, song):
    """update_file(set=...) on an audio file reaches the format writer (when the audio
    kind is registered) and its listeners hear the format fields. "tags" is not a writer
    field: the keyword slot is written only through the keyword contract."""
    svc = host.get_service("music_metadata")
    rel, ap = song
    heard = []
    svc.on_written(lambda r, a, f, w: heard.append((r, f, w)))
    before = at.read_audio_metadata(ap)["keywords"]
    out = svc.write_meta(rel, ap, {"title": "T", "description": "D", "tags": ["a", " ", "b"]})
    assert out == {"file_written": True}
    m = at.read_audio_metadata(ap)
    assert (m["title"], m["comment"], m["keywords"]) == ("T", "D", before)
    assert heard[-1] == (rel, {"title": "T", "comment": "D"}, True)
    out = svc.write_meta(rel, ap, {"title": "U"}, dont_write=True)
    assert out == {"file_written": False} and heard[-1] == (rel, {"title": "U"}, False)
    assert at.read_audio_metadata(ap)["title"] == "T"
    assert svc.write_meta(rel, ap + ".missing", {"title": "x"}) is None


def test_service_shape(host):
    svc = host.get_service("music_metadata")
    assert isinstance(svc, SimpleNamespace)
    for name in ("read_tags", "write_tags", "read_raw", "write_raw", "read_keywords",
                 "keyword_patch", "split_keywords", "embedded_cover", "sniff_mime",
                 "write_cover", "generated_cover", "embedded_lyrics", "write_meta",
                 "on_written", "is_audio"):
        assert callable(getattr(svc, name)), name
    assert ".mp3" in svc.MUSIC_EXTS and "tags" not in svc.WRITER_FIELDS
    assert "description" in svc.WRITER_FIELDS
    assert {"applies", "read", "write"} <= set(vars(svc.keywords))
