"""! @file
@brief Names against contents through the media registry, every module's identify hook
together (core: pictures / video, music: audio, books: documents / text, comics:
archives): each sample is right under its own name and mislabeled under every other
book / audio / comic extension, except the names written out here as also right."""
import os
import shutil
import subprocess

import pytest

from modules.books.tests.test_book_id import FILES as BOOK_FILES, zip_bytes, JPEG
from modules.music.tests.test_audio_id import ENC, id3

## @brief Other registered extensions that rightly name a sample's content.
ALSO_RIGHT = {
    "song.ogg": {".oga"}, "song.opus": {".ogg", ".oga"}, "flac.oga": {".ogg"}, "song.aiff": {".aif"},
    "song.m4a": {".m4p"},
    "book.mobi": {".azw", ".azw3", ".kf8", ".pdb"}, "blank.mobi": {".azw", ".azw3", ".kf8", ".pdb"},
    "book.azw3": {".azw", ".mobi", ".kf8", ".pdb"}, "book.kfx": {".azw"}, "book.lrf": {".lrx"},
    "book.fb2": {".txt"}, "utf16.fb2": {".txt"}, "book.opf": {".txt"},
    "book.html": {".htm", ".txt"}, "mentions.html": {".htm", ".txt"},
    "plain.htm": {".txt", ".html", ".pdb"}, "protein.pdb": {".txt", ".htm", ".html"},
    "latin1.txt": {".htm", ".html", ".pdb"},
}


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    d = tmp_path_factory.mktemp("types")
    out = {}
    files = dict(BOOK_FILES)
    files.update({
        "comic.cbz": zip_bytes([("p%d.jpg" % i, JPEG) for i in range(5)]),
        "comic.cbr": b"Rar!\x1a\x07\x01\x00" + b"\x00" * 200,
        "comic.cb7": b"7z\xbc\xaf\x27\x1c" + b"\x00" * 200,
    })
    for name, data in files.items():
        (d / name).write_bytes(data)
        out[name] = str(d / name)
    if shutil.which("ffmpeg"):
        for name, opts in dict(ENC, **{"song.m4a": ["-c:a", "aac"], "song.wma": ["-c:a", "wmav2"]}).items():
            p = str(d / name)
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=1"] + opts + [p], check=True)
            out[name] = p
        with open(out["song.flac"], "rb") as f:
            (d / "id3.flac").write_bytes(id3() + f.read())
        out["id3.flac"] = str(d / "id3.flac")
    return out


def test_every_name_against_every_content(host, samples):
    media = host.media
    if not {".epub", ".cbz", ".mp3"} <= media.registered_exts("exts"):
        pytest.skip("books, comics or music off")
    names = media.registered_exts("exts")
    wrong = []
    for sample, p in samples.items():
        own = os.path.splitext(sample)[1]
        if media.mislabeled(p, own) is not None:
            wrong.append((sample, own, "own name refused"))
        for ext in sorted(names - {own}):
            right = ext in ALSO_RIGHT.get(sample, ())
            if (media.mislabeled(p, ext) is None) != right:
                wrong.append((sample, ext, "accepted" if not right else "refused"))
    assert not wrong, wrong


def test_uploads_keep_a_tagged_flac(host, samples):
    """sniff_ext (the upload check) asks the hooks what sits behind an ID3 tag: a tagged
    FLAC is not renamed .mp3."""
    if "id3.flac" not in samples or not host.media.is_audio("x.flac"):
        pytest.skip("ffmpeg or music off")
    assert host.media.sniff_ext(samples["id3.flac"]) == ".flac"