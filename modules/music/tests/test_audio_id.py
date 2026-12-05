"""! @file
@brief audio_id: the music module's identify hook. Every format, encoded by ffmpeg, is
right under its own name and names only its own extensions (the cross check of every
format under every name runs through the registry in the integrity tests); an ID3 tag in front does not make a file an MP3; damaged or unknown bytes
and other kinds' files get no verdict."""
import os
import shutil
import subprocess

import pytest

from modules.music import audio_id

AUDIO = {".mp3", ".flac", ".m4a", ".m4p", ".aac", ".ogg", ".oga", ".opus", ".wav", ".wma", ".aiff", ".aif"}
ENC = {  # name -> ffmpeg output options (MP4 / ASF containers are the core's, not here)
    "song.mp3": ["-c:a", "libmp3lame"],
    "bare.mp3": ["-c:a", "libmp3lame", "-write_xing", "0", "-id3v2_version", "0"],
    "song.mp2": ["-c:a", "mp2"],
    "song.flac": ["-c:a", "flac"],
    "song.aac": ["-c:a", "aac", "-f", "adts"],
    "song.ogg": ["-c:a", "libvorbis"],
    "song.opus": ["-c:a", "libopus"],
    "flac.oga": ["-c:a", "flac", "-f", "ogg"],
    "song.wav": ["-c:a", "pcm_s16le"],
    "song.aiff": ["-c:a", "pcm_s16be"],
}


def id3(body=b"\x00" * 64):
    """! @brief An ID3v2.4 tag with a title, as a tagger puts in front of a file."""
    frame = b"TIT2" + (6).to_bytes(4, "big") + b"\x00\x00" + b"\x03Song\x00"
    n = len(frame + body)
    return b"ID3\x04\x00\x00" + bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F]) \
        + frame + body


@pytest.fixture(scope="module")
def songs(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("audio")
    out = {}
    for name, opts in ENC.items():
        p = str(d / name)
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=2"] + opts + [p], capture_output=True)
        if r.returncode == 0 and os.path.getsize(p):
            out[name] = p
    for src, dst in (("song.flac", "id3.flac"), ("song.aac", "id3.aac"), ("song.wav", "id3.wav")):
        with open(out[src], "rb") as f:
            (d / dst).write_bytes(id3() + f.read())
        out[dst] = str(d / dst)
    return out


def test_each_format_is_right_under_its_own_name(songs):
    for name, p in songs.items():
        found = audio_id.identify(p)
        assert found is not None and os.path.splitext(name)[1] in found[2], (name, found)
        assert len(found[2] & AUDIO) <= 3, (name, found)     # a format, not "any audio"


def test_what_a_name_may_say(songs):
    names = lambda n: audio_id.identify(songs[n])[2]
    assert {".opus", ".ogg", ".oga"} <= names("song.opus") and ".flac" not in names("song.opus")
    assert ".opus" not in names("song.ogg")                  # Vorbis is no Opus
    assert {".aiff", ".aif"} <= names("song.aiff")
    assert ".mp3" not in names("song.mp2")                   # MPEG layer II is an .mp2


def test_an_id3_tag_does_not_make_a_file_an_mp3(songs):
    for name, fmt in (("id3.flac", "flac"), ("id3.aac", "aac"), ("id3.wav", "wav")):
        assert audio_id.identify(songs[name])[0] == fmt, name


def test_no_verdict_without_proof(tmp_path):
    cases = {
        "junk.mp3": bytes(range(256)) * 40,
        "one_frame.mp3": b"\xff\xfb\x90\x00" + b"\x55" * 30,   # one header, nothing after
        "empty.flac": b"",
        "tag_only.mp3": id3(),
        "page.mp3": b"<!DOCTYPE html><html><body>Not found</body></html>",   # the books module's
        "doc.flac": b"%PDF-1.7\n%%EOF\n",
        "pic.mp3": b"\x89PNG\r\n\x1a\n" + b"\x00" * 64,          # the core's
    }
    for name, data in cases.items():
        p = tmp_path / name
        p.write_bytes(data)
        assert audio_id.identify(str(p)) is None, name