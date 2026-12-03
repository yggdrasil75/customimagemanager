"""! @file
@brief Description and keywords follow the MWG homes through exiv2: the sidecar's
dc:description / dc:subject, and every copy the media file already carries (EXIF
ImageDescription, IPTC Caption-Abstract / Keywords, Windows XPComment / XPKeywords,
embedded XMP) and every other copy inside the sidecar kept in step on write. A
cleared field stays cleared. Suggestions (unconfirmed tags) are public keywords with
the "?" prefix the app sorts them by."""
import os
import shutil
import subprocess

import pytest
from PIL import Image

pyexiv2 = pytest.importorskip("pyexiv2")


def _jpeg(app, name, exif=None, iptc=None, xmp=None):
    p = os.path.join(app.MEDIA_DIR, name)
    Image.new("RGB", (32, 24), (200, 10, 10)).save(p, "JPEG")
    with pyexiv2.Image(p) as img:
        if exif:
            img.modify_exif(exif)
        if iptc:
            img.modify_iptc(iptc)
        if xmp:
            img.modify_xmp(xmp)
    return p


def _embedded(p):
    with pyexiv2.Image(p) as img:
        return img.read_exif(), img.read_iptc(), img.read_xmp()


@pytest.fixture
def jpeg(app):
    made = []

    def make(name, **kw):
        made.append(name)
        return _jpeg(app, name, **kw)
    yield make
    for name in made:
        app._purge_file_everywhere(name)
        for ext in (".jpg", ".xmp"):
            try:
                os.remove(os.path.join(app.MEDIA_DIR, os.path.splitext(name)[0] + ext))
            except OSError:
                pass


@pytest.fixture
def mwg_sync_setting(app):
    saved = app.state.get("metadata_mwg_sync", True)
    yield lambda v: app.state.__setitem__("metadata_mwg_sync", v)
    app.state["metadata_mwg_sync"] = saved


def test_legacy_iptc_is_read_when_there_is_no_xmp(app, jpeg):
    p = jpeg("mwg_iptc.jpg", iptc={"Iptc.Application2.Keywords": ["harbour", "boat"],
                                   "Iptc.Application2.Caption": "From the pier"})
    m = app.read_metadata(p)
    assert m["tags"] == ["harbour", "boat"]
    assert m["description"] == "From the pier"


def test_edit_updates_every_embedded_copy(app, jpeg):
    p = jpeg("mwg_sync.jpg",
             exif={"Exif.Image.ImageDescription": "old", "Exif.Image.XPComment": "old",
                   "Exif.Image.XPKeywords": "k1;k2"},
             iptc={"Iptc.Application2.Caption": "old", "Iptc.Application2.Keywords": ["k1", "k2"]},
             xmp={"Xmp.dc.subject": ["k1", "k2"], "Xmp.dc.description": "old"})
    r = app.update_file("mwg_sync.jpg", set={"description": "Nöw", "tags": ["sea", "?gull"]})
    assert r["success"], r
    exif, iptc, xmp = _embedded(p)
    assert exif["Exif.Image.ImageDescription"] == "Nöw"
    assert exif["Exif.Image.XPComment"] == "Nöw"
    assert exif["Exif.Image.XPKeywords"] == "sea; ?gull"
    assert iptc["Iptc.Application2.Caption"] == "Nöw"
    assert iptc["Iptc.Application2.Keywords"] == ["sea", "?gull"]
    assert iptc.get("Iptc.Envelope.CharacterSet") == "\x1b%G", "non-ASCII IPTC is marked UTF-8"
    assert xmp["Xmp.dc.subject"] == ["sea", "?gull"]
    assert xmp["Xmp.dc.description"] == {'lang="x-default"': "Nöw"}

    side = os.path.splitext(p)[0] + ".xmp"
    with pyexiv2.Image(side) as img:
        sx = img.read_xmp()
    assert sx["Xmp.dc.subject"] == ["sea", "?gull"], "suggestions stay public, prefixed"
    assert "Xmp.xmp.MetadataDate" in sx
    m = app.read_metadata(p)
    assert m["tags"] == ["sea", "?gull"] and m["description"] == "Nöw"


def test_cleared_description_and_removed_tag_stay_gone(app, jpeg):
    p = jpeg("mwg_clear.jpg",
             exif={"Exif.Image.ImageDescription": "keep?", "Exif.Image.XPKeywords": "a;b"},
             iptc={"Iptc.Application2.Keywords": ["a", "b"]})
    assert app.read_metadata(p)["tags"] == ["a", "b"]
    assert app.update_file("mwg_clear.jpg", set={"description": ""}, remove={"tags": ["b"]})["success"]
    m = app.read_metadata(p)
    assert m["description"] == "" and m["tags"] == ["a"]
    exif, iptc, _ = _embedded(p)
    assert "Exif.Image.ImageDescription" not in exif
    assert iptc["Iptc.Application2.Keywords"] == ["a"]


def test_sidecar_wins_even_when_the_file_cannot_be_synced(app, jpeg, mwg_sync_setting):
    """With the embedded sync off (or a format exiv2 can't write), the stale copies
    stay in the file but never come back over the sidecar."""
    mwg_sync_setting(False)
    p = jpeg("mwg_off.jpg", exif={"Exif.Image.ImageDescription": "stale",
                                  "Exif.Image.XPKeywords": "x;y"})
    assert app.update_file("mwg_off.jpg", set={"description": "", "tags": []}, force=True)["success"]
    exif, _, _ = _embedded(p)
    assert exif["Exif.Image.ImageDescription"] == "stale", "sync off: the file is not touched"
    m = app.read_metadata(p)
    assert m["description"] == "" and m["tags"] == []


def test_nothing_is_added_to_a_file_without_those_fields(app, jpeg):
    p = jpeg("mwg_bare.jpg")
    before = open(p, "rb").read()
    assert app.update_file("mwg_bare.jpg", set={"description": "d", "tags": ["t"]})["success"]
    assert open(p, "rb").read() == before


def test_jxl_camera_description_can_be_cleared(app):
    """A JPEG converted to JXL keeps its camera EXIF (exiv2 can't write into the JXL):
    the reconciled sidecar wins over it once the app has written one."""
    if not shutil.which("cjxl"):
        pytest.skip("cjxl not installed")
    src = os.path.join(app.MEDIA_DIR, "cam_src.jpg")
    _jpeg(app, "cam_src.jpg", exif={"Exif.Image.ImageDescription": "OLYMPUS DIGITAL CAMERA"})
    p = os.path.join(app.MEDIA_DIR, "mwg_cam.jxl")
    try:
        subprocess.run(["cjxl", "--quiet", src, p], check=True)
        assert app.read_metadata(p)["description"] == "OLYMPUS DIGITAL CAMERA"
        assert app.update_file("mwg_cam.jxl", set={"description": ""})["success"]
        assert app.read_metadata(p)["description"] == ""
    finally:
        app._purge_file_everywhere("mwg_cam.jxl")
        for f in (src, p, os.path.splitext(p)[0] + ".xmp"):
            try:
                os.remove(f)
            except OSError:
                pass


def test_sidecar_copies_follow_and_folds_still_import(app, jpeg):
    p = jpeg("mwg_acd.jpg")
    assert app.update_file("mwg_acd.jpg", force=True)["success"]
    app.update_file("mwg_acd.jpg", xmp={"Xmp.acdsee.Caption": "acd cap",
                                        "Xmp.acdsee.Keywords": ["acdkw"],
                                        "Xmp.lr.hierarchicalSubject": ["Places|Paris"]})
    m = app.read_metadata(p)
    assert m["description"] == "acd cap" and {"acdkw", "Paris"} <= set(m["tags"]), \
        "properties another program adds to the sidecar are still imported"
    assert app.update_file("mwg_acd.jpg", set={"description": ""},
                           remove={"tags": ["acdkw", "Paris"]})["success"]
    m = app.read_metadata(p)
    assert m["description"] == "" and not {"acdkw", "Paris"} & set(m["tags"])