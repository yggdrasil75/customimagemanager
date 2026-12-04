"""! @file
@brief Integrity health checks for songs and books: how much of a track does not decode
or is missing (MP3 / M4A / FLAC by their header's length, WAV by its data chunk, Ogg by
its end mark), and how much of a book is lost (zip members failing their CRC, EPUB
chapters missing from the archive, PDF pages whose content is gone, MOBI records past
the end, FB2 that does not parse). Songs in a music section and books have no files
row: they are still found by the deep pass, checked, and listed."""
import os
import shutil
import struct
import subprocess
import zipfile

import pytest

from modules.integrity import damage

ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _tone(path, ext, seconds=30):
    extra = {"opus": ["-c:a", "libopus"]}.get(ext, [])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
                   + extra + [path], check=True)


def _cut(src, dst, frac):
    data = open(src, "rb").read()
    open(dst, "wb").write(data[:int(len(data) * frac)])


@ffmpeg
@pytest.mark.parametrize("ext", ["mp3", "m4a", "flac", "wav", "ogg", "opus"])
def test_intact_audio_is_clean(tmp_path, ext):
    p = str(tmp_path / f"ok.{ext}")
    _tone(p, ext)
    r = damage.audio_damage(p)
    assert r["damage"] == 0.0, r


@ffmpeg
@pytest.mark.parametrize("ext,low", [("mp3", 0.3), ("m4a", 0.3), ("flac", 0.3), ("wav", 0.3), ("ogg", 0.0), ("opus", 0.0)])
def test_audio_cut_short_is_found(tmp_path, ext, low):
    ok, cut = str(tmp_path / f"ok.{ext}"), str(tmp_path / f"cut.{ext}")
    _tone(ok, ext, 60)
    _cut(ok, cut, 0.55)
    r = damage.audio_damage(cut)
    assert r["damage"] and r["damage"] > low, r
    assert r["detail"]


@ffmpeg
def test_garbled_audio_and_junk(tmp_path):
    ok = str(tmp_path / "ok.mp3")
    _tone(ok, "mp3", 60)
    b = bytearray(open(ok, "rb").read())
    mid = len(b) // 2
    for i in range(mid, mid + 30000):
        b[i] = (b[i] * 7 + 13) & 255
    bad = str(tmp_path / "bad.mp3")
    open(bad, "wb").write(bytes(b))
    r = damage.audio_damage(bad)
    assert 0 < r["damage"] < 0.2, r
    junk = str(tmp_path / "junk.mp3")
    open(junk, "wb").write(os.urandom(40000))
    assert damage.audio_damage(junk)["damage"] == 1.0


def _epub(path, chapters=6, drop=None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/c.opf"/></rootfiles></container>')
        z.writestr("OEBPS/c.opf",
                   '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
                   + "".join(f'<item id="c{i}" href="ch{i}.xhtml"/>' for i in range(chapters))
                   + '</manifest><spine>' + "".join(f'<itemref idref="c{i}"/>' for i in range(chapters))
                   + '</spine></package>')
        for i in range(chapters):
            if i != drop:
                z.writestr(f"OEBPS/ch{i}.xhtml", "<html><body><p>" + ("words %d " % i) * 4000
                           + "</p></body></html>", compress_type=zipfile.ZIP_DEFLATED)


def test_book_formats(tmp_path):
    ok = str(tmp_path / "ok.epub")
    _epub(ok)
    assert damage.book_damage(ok, "epub")["damage"] == 0.0
    miss = str(tmp_path / "miss.epub")
    _epub(miss, drop=2)
    r = damage.book_damage(miss, "epub")
    assert abs(r["damage"] - 1 / 6) < 0.01 and "ch2.xhtml" in r["detail"]
    cut = str(tmp_path / "cut.epub")
    _cut(ok, cut, 0.5)
    assert damage.book_damage(cut, "epub")["damage"] == 1.0
    # a PalmDB (MOBI) with half its records past the end
    n = 8
    recs = [b"R" * 500] * n
    hdr = bytearray(78); hdr[60:68] = b"BOOKMOBI"; hdr[76:78] = struct.pack(">H", n)
    off, table = 78 + 8 * n + 2, b""
    for r_ in recs:
        table += struct.pack(">I", off) + b"\0" * 4; off += len(r_)
    mobi = bytes(hdr) + table + b"\0\0" + b"".join(recs)
    m_ok, m_cut = str(tmp_path / "ok.mobi"), str(tmp_path / "cut.mobi")
    open(m_ok, "wb").write(mobi)
    open(m_cut, "wb").write(mobi[:len(mobi) // 2])
    assert damage.book_damage(m_ok, "mobi")["damage"] == 0.0
    assert 0.3 < damage.book_damage(m_cut, "mobi")["damage"] <= 0.6
    fb = str(tmp_path / "bad.fb2")
    open(fb, "w").write("<FictionBook><body><p>hi</body>")
    assert damage.book_damage(fb, "fb2")["damage"] == 1.0
    assert damage.book_damage(str(tmp_path / "x.txt"), "text").get("skipped")


def test_pdf_pages_lost(tmp_path):
    fitz = pytest.importorskip("pymupdf")
    doc = fitz.open()
    for i in range(12):
        doc.new_page().insert_text((72, 72), f"page {i} " * 30)
    doc.new_page()                                  # a blank page is not damage
    ok = str(tmp_path / "ok.pdf")
    doc.save(ok)
    doc.close()
    assert damage.book_damage(ok, "pdf")["damage"] == 0.0
    cut = str(tmp_path / "cut.pdf")
    _cut(ok, cut, 0.5)
    r = damage.book_damage(cut, "pdf")
    assert r["damage"] and r["damage"] > 0.1, r


@ffmpeg
def test_songs_and_books_without_files_rows_are_checked_and_listed(app, client, host):
    """A song in a music section has no files row; it is checked (by the API and by the
    deep pass's second phase) and listed as audio."""
    if host.get_service("music") is None:
        pytest.skip("music module off")
    rel_bad, rel_ok = "music/Damaged/Album/cut.mp3", "music/Damaged/Album/ok.mp3"
    ap_ok = os.path.join(app.MEDIA_DIR, rel_ok)
    ap_bad = os.path.join(app.MEDIA_DIR, rel_bad)
    os.makedirs(os.path.dirname(ap_ok), exist_ok=True)
    _tone(ap_ok, "mp3", 60)
    _cut(ap_ok, ap_bad, 0.5)
    try:
        for rel in (rel_ok, rel_bad):
            app._index_file(rel, force=True)
        db = app.module_host.db()
        assert db.execute("SELECT 1 FROM files WHERE rel_path=?", (rel_bad,)).fetchone() is None
        assert db.execute("SELECT 1 FROM music WHERE rel_path=?", (rel_bad,)).fetchone() is not None
        # the deep pass's second phase (songs / books without a files row) finds both
        h = host.get_service("integrity")["health"]
        found, cur = [], ""
        while True:
            nxt = h["next_media_pending"](cur)
            if nxt is None:
                break
            found.append(nxt)
            cur = nxt
        assert {rel_ok, rel_bad} <= set(found)
        r = client.post("/api/corrupt/check", json={"filenames": [rel_ok, rel_bad]}).get_json()
        assert r["results"][rel_ok]["damage"] == 0.0
        assert r["results"][rel_bad]["damage"] >= 0.4
        items = client.get("/api/corrupt/list").get_json()["items"]
        hit = [i for i in items if i["filename"] == rel_bad]
        assert hit and hit[0]["kind"] == "audio", items
        assert not any(i["filename"] == rel_ok for i in items)
        left = []
        cur = ""
        while (nxt := h["next_media_pending"](cur)) is not None:
            left.append(nxt); cur = nxt
        assert rel_ok not in left and rel_bad not in left, "checked: not pending until they change"
    finally:
        for rel in (rel_ok, rel_bad):
            host.emit("file.deleted", rel_path=rel)
        shutil.rmtree(os.path.join(app.MEDIA_DIR, "music"), ignore_errors=True)