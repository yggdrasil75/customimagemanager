"""! @file
@brief The easy fields of every audio container round-trip (moved from the music
module): the comment (ID3 COMM, Vorbis COMMENT, MP4, ASF) and the keywords (ID3 TKWD,
MP4 keyw, Vorbis / ASF KEYWORDS) live in the file; the keyword slot as ExifTool names
it; the keyword patch for the "audio" container hits the same slot."""
import os
import shutil
import subprocess

import mutagen
import pytest

from modules.music_metadata import audio_tags as at

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _tone(path, ext):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    extra = {"opus": ["-c:a", "libopus"], "aac": ["-c:a", "aac", "-f", "adts"]}.get(ext, [])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1"] + extra + [path], check=True)


@pytest.mark.parametrize("ext", ["mp3", "wav", "aiff", "flac", "ogg", "opus", "m4a", "wma", "aac"])
def test_comment_and_fields_roundtrip_every_container(tmp_path, ext):
    p = str(tmp_path / f"t.{ext}")
    _tone(p, ext)
    assert at.write_audio_metadata(p, {"title": "Tïtle", "artist": "A", "comment": "A cömment",
                                       "keywords": ["chill", "nïght"]})
    m = at.read_audio_metadata(p)
    assert (m["title"], m["artist"], m["comment"], m["keywords"]) == \
        ("Tïtle", "A", "A cömment", ["chill", "nïght"])
    assert m["duration"] > 0.5, "the tagged file still reads as audio"
    assert at.read_keywords(p) == ["chill", "nïght"]
    assert at.write_audio_metadata(p, {"comment": "", "artist": "", "keywords": []}), \
        "clearing must not abort the write"
    m = at.read_audio_metadata(p)
    assert (m["title"], m["artist"], m["comment"], m["keywords"]) == ("Tïtle", "", "", [])


@pytest.mark.parametrize("ext", ["mp3", "wav", "flac", "ogg", "m4a", "wma", "aac"])
def test_a_track_number_keeps_the_album_total(tmp_path, ext):
    p = str(tmp_path / f"n.{ext}")
    _tone(p, ext)

    def said():
        _f, tags, _save = at._open_tags(p)
        return [str(tags[k][0]) for k in ("tracknumber", "discnumber")]
    assert at.write_audio_metadata(p, {"track": "3/12", "disc": "1/2"})
    assert said() == ["3/12", "1/2"]
    assert at.write_audio_metadata(p, {"track": 5, "disc": 2})
    assert said() == ["5/12", "2/2"]
    assert at.write_audio_metadata(p, {"title": "T", "track": "5"})
    assert said() == ["5/12", "2/2"]
    assert at.write_audio_metadata(p, {"track": "4/10"})
    assert said() == ["4/10", "2/2"]
    assert at.read_audio_metadata(p)["track"] == 4


def test_keywords_use_the_exiftool_fields(tmp_path):
    """ID3 'TKWD' PodcastKeywords and MP4 'keyw' Keyword, one comma-separated value."""
    for ext, key in (("mp3", "TKWD"), ("m4a", "keyw"), ("wav", "TKWD")):
        p = str(tmp_path / f"k.{ext}")
        _tone(p, ext)
        assert at.write_audio_metadata(p, {"keywords": ["chill", "night"]})
        f = mutagen.File(p)
        frame = f.tags[key] if key in f.tags else None
        assert frame is not None, f"{ext}: no {key} in {list(f.tags.keys())}"
        assert list(getattr(frame, "text", frame)) == ["chill, night"]


@pytest.mark.parametrize("ext", ["mp3", "wav", "flac", "ogg", "m4a", "wma", "aac"])
def test_keyword_patch_writes_the_keyword_slot(tmp_path, ext):
    """The raw patch keyword_patch builds lands where read_keywords looks, and [] clears."""
    p = str(tmp_path / f"p.{ext}")
    _tone(p, ext)
    res = at.write_raw_tags(p, at.keyword_patch(p, ["?odd one", "Rock", "rock", "AC/DC"]))
    assert res["success"], res
    assert at.read_keywords(p) == ["?odd one", "Rock", "AC/DC"]
    res = at.write_raw_tags(p, at.keyword_patch(p, []))
    assert res["success"], res
    assert at.read_keywords(p) == []


def test_split_keywords():
    assert at.split_keywords(["a, b;c", "B", "\0d"]) == ["a", "b", "c", "d"]
    assert at.split_keywords("x") == ["x"]
    assert at.is_audio("a/B.FLAC") and not at.is_audio("a/b.jpg")
