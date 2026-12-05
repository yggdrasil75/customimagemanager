"""! @file
@brief Names against contents through the media registry, with whichever modules are
loaded (core: pictures / video, music: audio, books: documents / text, comics:
archives). Each sample is checked only when the module that reads its format is there:
it must be right under its own name and mislabeled under every other registered
extension, except the names written out here as also right. Nothing here imports
another module; a missing one only leaves its samples out."""
import io
import os
import shutil
import struct
import subprocess
import zipfile

import pytest

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 60


def _zip(members, first=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        if first:
            z.writestr(zipfile.ZipInfo(first[0]), first[1])
        for name, data in members:
            z.writestr(name, data)
    return buf.getvalue()


def _palm(code):
    n, first = 3, 78 + 8 * 3 + 2
    hdr = b"My_Book".ljust(32, b"\x00") + b"\x00" * 28 + code + b"\x00" * 8 + struct.pack(">H", n)
    return hdr + b"".join(struct.pack(">II", first + 100 * i, i) for i in range(n)) + b"\x00" * 302


## @brief name -> bytes; read by the module that registers the name's extension.
BUILT = {
    "book.epub": _zip([("META-INF/container.xml", "<c/>"), ("c.opf", "<package/>")],
                      first=("mimetype", "application/epub+zip")),
    "book.docx": _zip([("[Content_Types].xml", "<x/>"), ("word/document.xml", "<w/>")]),
    "book.mobi": _palm(b"BOOKMOBI"),
    "book.pdf": b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
    "book.rtf": b"{\\rtf1\\ansi Some text.}",
    "book.html": b"<!DOCTYPE html><html><body><p>Chapter one.</p></body></html>",
    "comic.cbz": _zip([("p%d.jpg" % i, JPEG) for i in range(5)]),
    "comic.cbr": b"Rar!\x1a\x07\x01\x00" + b"\x00" * 200,
    "comic.cb7": b"7z\xbc\xaf\x27\x1c" + b"\x00" * 200,
}
## @brief name -> ffmpeg output options.
ENCODED = {
    "song.mp3": ["-c:a", "libmp3lame"], "song.flac": ["-c:a", "flac"],
    "song.aac": ["-c:a", "aac", "-f", "adts"], "song.m4a": ["-c:a", "aac"],
    "song.ogg": ["-c:a", "libvorbis"], "song.opus": ["-c:a", "libopus"],
    "song.wav": ["-c:a", "pcm_s16le"], "song.aiff": ["-c:a", "pcm_s16be"], "song.wma": ["-c:a", "wmav2"],
}
## @brief Other extensions that rightly name a sample's content (checked when registered).
ALSO_RIGHT = {
    "song.ogg": {".oga"}, "song.opus": {".ogg", ".oga"}, "song.aiff": {".aif"}, "song.m4a": {".m4p"},
    "book.mobi": {".azw", ".azw3", ".kf8", ".pdb"}, "book.html": {".htm", ".txt"},
}


def _id3(data):
    """! @brief An ID3v2.4 tag in front of `data`, as some taggers write it."""
    body = b"TIT2" + (6).to_bytes(4, "big") + b"\x00\x00\x03Song\x00" + b"\x00" * 64
    n = len(body)
    return b"ID3\x04\x00\x00" + bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F]) \
        + body + data


@pytest.fixture(scope="module")
def samples(tmp_path_factory):
    d = tmp_path_factory.mktemp("types")
    out = {}
    for name, data in BUILT.items():
        (d / name).write_bytes(data)
        out[name] = str(d / name)
    if shutil.which("ffmpeg"):
        for name, opts in ENCODED.items():
            p = str(d / name)
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                                "sine=frequency=440:duration=1"] + opts + [p], capture_output=True)
            if r.returncode == 0:
                out[name] = p
        if "song.flac" in out:
            with open(out["song.flac"], "rb") as f:
                (d / "id3.flac").write_bytes(_id3(f.read()))
            out["id3.flac"] = str(d / "id3.flac")
    return out


def test_every_name_against_every_content(host, samples):
    media = host.media
    names = media.registered_exts("exts")
    # a sample counts only when a loaded module reads its extension (its format's owner)
    checked = {s: p for s, p in samples.items() if os.path.splitext(s)[1] in names}
    if not checked:
        pytest.skip("no module that reads these formats is loaded")
    wrong = []
    for sample, p in checked.items():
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
    if "id3.flac" not in samples or ".flac" not in host.media.registered_exts("exts"):
        pytest.skip("ffmpeg or the music module missing")
    assert host.media.sniff_ext(samples["id3.flac"]) == ".flac"