"""! @file
@brief The export module: a jpg / png export embeds the file's resolved XMP packet, read
through the metadata service (`xmp_packet`: the sidecar's, else the embedded one), minus
the app's private mm:* blobs; the module reads no metadata package file itself."""
import io
import os
import shutil

import pytest

from cimtest import media_path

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
