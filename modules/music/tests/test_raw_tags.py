"""! @file
@brief The "audio" metadata container: a module reads and writes its own raw tags
(ID3 TXXX, Vorbis comments, MP4 freeform atoms) through the metadata service, the
file is replaced only after the new tags read back, and the audio still decodes."""
import os
import shutil
import subprocess

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

_KEY = {"mp3": "TXXX:cimtest", "flac": "CIMTEST", "ogg": "CIMTEST",
        "m4a": "----:com.apple.iTunes:cimtest", "aac": "TXXX:cimtest"}


def _tone(path, ext):
    extra = {"aac": ["-c:a", "aac", "-f", "adts"]}.get(ext, [])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1"] + extra + [path], check=True)


@pytest.mark.parametrize("ext", sorted(_KEY))
def test_raw_tag_round_trip(tmp_path, ext):
    from modules.music import music_lib as ml
    p = str(tmp_path / f"t.{ext}")
    _tone(p, ext)
    key = _KEY[ext]
    res = ml.write_raw_tags(p, {key: "hello"})
    assert res["success"] and res["written"] == [key], res
    assert ml.read_raw_tags(p, [key]) == {key: "hello"}
    assert ml.read_audio_metadata(p)["duration"] > 0.5
    res = ml.write_raw_tags(p, {key: None})
    assert res["success"] and ml.read_raw_tags(p, [key]) == {}
    assert not [f for f in os.listdir(tmp_path) if f != f"t.{ext}"], "no temp file left"


def test_binary_id3_frame_is_refused_and_file_untouched(tmp_path):
    from modules.music import music_lib as ml
    p = str(tmp_path / "t.mp3")
    _tone(p, "mp3")
    before = open(p, "rb").read()
    res = ml.write_raw_tags(p, {"APIC:": "x"})
    assert res["success"] and res["skipped"] and not res["written"]
    assert open(p, "rb").read() == before


def test_audio_container_through_the_metadata_service(app, host):
    svc = host.get_service("metadata")
    rel = "cimtest_raw/raw_song.mp3"
    ap = os.path.join(app.MEDIA_DIR, rel)
    os.makedirs(os.path.dirname(ap), exist_ok=True)
    _tone(ap, "mp3")
    try:
        out = svc.write(rel, {"audio:TXXX:mood": "calm"})
        assert out["success"] and "audio:TXXX:mood" in out["changed"], out
        assert svc.read(rel, ["audio:TXXX:mood"]) == {"audio:TXXX:mood": "calm"}
        assert "audio:TXXX:mood" in svc.read(rel, ["audio:*"])
    finally:
        shutil.rmtree(os.path.dirname(ap), ignore_errors=True)
