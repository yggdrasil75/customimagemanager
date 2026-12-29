"""! @file
@brief The export module: a jpg / png export embeds the file's resolved XMP packet, read
through the metadata service (`xmp_packet`: the sidecar's, else the embedded one), minus
the app's private mm:* blobs; the module reads no metadata package file itself."""
import io
import os
import shutil
import wave
import zipfile

import pytest

from cimtest import media_path, png_bytes

pyexiv2 = pytest.importorskip("pyexiv2")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _place_jpeg(rel, size=(64, 48)):
    """! @brief A JPEG in the test library (no metadata of its own)."""
    from PIL import Image
    fp = media_path(rel)
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    Image.new("RGB", size, (90, 120, 150)).save(fp, "JPEG")
    return fp


def test_export_reads_metadata_through_the_service_only():
    with open(os.path.join(ROOT, "module.py"), encoding="utf-8") as f:
        src = f.read()
    assert "modules.metadata" not in src and "xmp_import" not in src
    assert 'get_service("metadata")' in src


def test_png_export_embeds_the_sidecar_packet(client, host):
    rel = "export_xmp/a.jpg"
    fp = _place_jpeg(rel)
    try:
        host.core.index_file(rel, force=True)
        res = host.update_file(rel, xmp={"dc.source": "https://example.org/a"})
        assert res["success"], res
        meta = host.get_service("metadata")
        packet = meta.xmp_packet(rel)
        assert "https://example.org/a" in packet
        assert meta.xmp_packet(fp) == packet                    # rel or absolute
        assert meta.xmp_packet("export_xmp/none.jpg") == ""
        r = client.post("/api/export", json={"files": [rel], "format": "png"})
        assert r.status_code == 200, r.get_data(as_text=True)[:300]
        img = pyexiv2.ImageData(r.data)
        try:
            xmp = img.read_xmp() or {}
        finally:
            img.close()
        assert xmp.get("Xmp.dc.source") == "https://example.org/a"
        assert not any(k.startswith("Xmp.mm.") for k in xmp)
        from PIL import Image
        with Image.open(io.BytesIO(r.data)) as im:
            assert im.format == "PNG" and im.size == (64, 48)
    finally:
        host.db().execute("DELETE FROM files WHERE rel_path=?", (rel,))
        host.db().commit()
        shutil.rmtree(os.path.dirname(fp), ignore_errors=True)


def test_each_kind_has_its_own_formats(client):
    b = next(b for b in client.get("/api/module_ui").get_json()["buttons"] if b["id"] == "export_file")
    of = lambda kind: [o["value"] for o in b["options"] if not o.get("kinds") or kind in o["kinds"]]
    assert of("image") == ["jpg", "png", "original", "stored", "jxl"]
    assert of("video") == ["original", "stored", "mp4", "webm"]
    assert of("audio") == ["original", "stored", "mp3", "flac"]
    assert of("book")[:2] == ["original", "stored"] and "jpg" not in of("book")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_songs_convert_and_other_kinds_go_out_as_stored(client):
    rel = "export_kinds/tone.wav"
    fp = media_path(rel)
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    with wave.open(fp, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(b"\0\1" * 8000)
    try:
        ex = lambda f: client.post("/api/export", json={"files": [rel], "format": f})
        r = ex("flac")
        assert r.data[:4] == b"fLaC" and "tone.flac" in r.headers["Content-Disposition"], r.data[:300]
        with open(fp, "rb") as f:
            was = f.read()
        assert ex("jpg").data == was and ex("original").data == was
        assert ex("exe").status_code == 400
    finally:
        shutil.rmtree(os.path.dirname(fp), ignore_errors=True)


def test_a_zip_holds_every_file_of_a_long_selection(client, app, host):
    rels = []
    try:
        for i in range(210):
            rel = f"export_many/{i // 105}/{i % 105:03d}.png"
            path = os.path.join(app.MEDIA_DIR, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(png_bytes(8, 8, seed=i))
            rels.append(rel)
        for fmt in ("stored", "jpg"):
            r = client.post("/api/export", json={"files": rels, "format": fmt})
            names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
            assert len(names) == len(set(names)) == 210, fmt
    finally:
        shutil.rmtree(os.path.join(app.MEDIA_DIR, "export_many"), ignore_errors=True)
