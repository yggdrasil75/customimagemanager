"""! @file
@brief A song's keyword slot (ID3 TKWD, Vorbis / ASF KEYWORDS, MP4 keyw) as the native
home of XMP dc:subject: read through the metadata service while the song's sidecar has
none, adopted into the sidecar when the music module indexes the song, and written
(through update_file and the "audio" container, the on_written listeners hearing it)
whenever dc:subject changes - by the tagging module, which knows nothing of audio."""
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from modules.music_metadata import audio_tags as at

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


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


def _tags(host):
    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    return tg


def _sidecar_subject(host, rel):
    return host.get_service("metadata").read(rel, ["xmp:dc:subject"]).get("xmp:dc:subject")


def test_the_slot_reads_as_dc_subject_before_any_sidecar(host, song):
    rel, ap = song
    assert at.write_audio_metadata(ap, {"keywords": ["Rock", "Live"]})
    assert not os.path.exists(os.path.splitext(ap)[0] + ".xmp")
    assert _sidecar_subject(host, rel) == ["Rock", "Live"]
    assert [t["tag"] for t in _tags(host).get(rel)] == ["general:Rock", "general:Live"]


def test_indexing_adopts_the_slot(host, song):
    rel, ap = song
    assert at.write_audio_metadata(ap, {"keywords": ["chill"]})
    adopt = host.get_service("metadata_adopt")
    adopt(rel, ap)
    with open(os.path.splitext(ap)[0] + ".xmp", encoding="utf-8") as f:
        assert "chill" in f.read()


def test_the_slot_follows_tag_writes(host, song):
    rel, ap = song
    heard = []
    host.get_service("music_metadata").on_written(lambda r, a, f, w: heard.append((r, f, w)))
    tg = _tags(host)
    assert tg.set(rel, ["cat", {"tag": "dog", "confirmed": False}])["success"]
    assert at.read_keywords(ap) == ["cat"], "the confirmed leaves go into the file's own slot"
    assert heard and heard[-1][1] == {"keywords": ["cat"]} and heard[-1][2] is True
    assert {"tag": "general:dog", "confirmed": False} in tg.get(rel), "suggestions stay in the tree"
    assert tg.set(rel, [])["success"]
    assert at.read_keywords(ap) == []


def test_a_tree_only_write_leaves_the_slot(host, song, monkeypatch):
    rel, ap = song
    tg = _tags(host)
    assert tg.set(rel, ["kept"])["success"]
    monkeypatch.setattr(tg, "flat_keywords", lambda: False)     # the tree only
    assert tg.set(rel, ["kept", "more"])["success"]
    assert at.read_keywords(ap) == ["kept"]


def test_writer_passes_fields_to_listeners(host, song):
    """update_file(set=...) on an audio file reaches the format writer (when the audio
    kind is registered) and its listeners hear the format fields. "tags" is not a writer
    field: the keyword slot follows dc:subject (the metadata module's native home)."""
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
    assert not hasattr(svc, "keywords"), "keywords are the tagging module's"
    assert callable(svc.keyword_slot.read) and callable(svc.keyword_slot.write)
