"""! @file
@brief copy_embedded: a derived picture gets every block of its source, whatever the color
profile is (none, padded, broken) and whatever blocks the target format has no place for."""
import io
import itertools

import numpy as np
import pyexiv2
import pytest
from PIL import Image, ImageCms

from modules.metadata import exif_export, icc, xmp_import

SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
PROFILES = {"none": None, "good": SRGB, "padded": SRGB + b"\0\0", "broken": b"no profile " * 20}
XMP = ('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
       '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:subject><rdf:Bag>'
       '<rdf:li>pier%s</rdf:li></rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>')


def _source(path, profile, xmp=XMP % ""):
    """! @brief A 40 x 30 picture with an artist, a keyword packet and this profile."""
    exif = Image.Exif()
    exif[315] = "Ann"
    kw = {"icc_profile": profile} if profile else {}
    fmt = path.suffix.lstrip(".")
    if fmt in ("jpg", "webp"):
        kw["xmp"] = xmp.encode()
    Image.new("RGB", (40, 30), "teal").save(path, exif=exif if fmt == "tif" else exif.tobytes(), **kw)


@pytest.mark.parametrize("src,dst,profile", itertools.product(("jpg", "png", "webp", "tif"), ("jpg", "png", "webp", "tif"),
                                                              PROFILES))
def test_every_block_arrives(tmp_path, src, dst, profile):
    a, b = tmp_path / f"a.{src}", tmp_path / f"b.{dst}"
    _source(a, PROFILES[profile])
    Image.fromarray(np.random.default_rng(1).integers(0, 255, (60, 80, 3), np.uint8)).save(b)
    pixels = np.asarray(Image.open(b).convert("RGB")).copy()
    assert exif_export.copy_embedded(str(a), str(b), 80, 60) == ""
    with pyexiv2.Image(str(b)) as img:
        exif = img.read_exif()
        assert exif["Exif.Image.Artist"] == "Ann" and exif["Exif.Image.Orientation"] == "1"
        if src in ("jpg", "webp"):
            assert img.read_xmp()["Xmp.dc.subject"] == ["pier"]
        assert bytes(img.read_icc() or b"") == (b"" if profile in ("none", "broken") else SRGB)
    assert np.array_equal(np.asarray(Image.open(b).convert("RGB")), pixels)


def test_a_malformed_packet_is_copied_cleaned(tmp_path):
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    _source(a, PROFILES["broken"], XMP % " & sea")
    Image.new("RGB", (8, 8)).save(b)
    assert exif_export.copy_embedded(str(a), str(b)) == ""
    with pyexiv2.Image(str(b)) as img:
        assert img.read_exif()["Exif.Image.Artist"] == "Ann"
        assert img.read_xmp()["Xmp.dc.subject"] == ["pier & sea"]


@pytest.mark.parametrize("ext", ["jpg", "webp"])
def test_a_picture_with_a_broken_profile_reads(tmp_path, ext):
    p = tmp_path / f"p.{ext}"
    _source(p, PROFILES["broken"])
    before = p.read_bytes()
    with xmp_import.open_image(str(p)) as img:
        assert img.read_exif()["Exif.Image.Artist"] == "Ann"
        assert img.read_xmp()["Xmp.dc.subject"] == ["pier"]
        with pytest.raises(RuntimeError):
            img.modify_exif({"Exif.Image.Artist": "Bob"})
    assert p.read_bytes() == before


def test_a_cmyk_profile_does_not_go_onto_other_pixels(tmp_path):
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    _source(a, SRGB[:16] + b"CMYK" + SRGB[20:])
    Image.new("RGB", (8, 8)).save(b)
    assert exif_export.copy_embedded(str(a), str(b)) == ""
    with pyexiv2.Image(str(b)) as img:
        assert not img.read_icc() and img.read_exif()["Exif.Image.Artist"] == "Ann"


@pytest.mark.parametrize("fmt", ["JPEG", "WEBP"])
def test_split_keeps_the_picture(fmt):
    out, big = io.BytesIO(), SRGB + bytes(150000)
    im = Image.fromarray(np.random.default_rng(2).integers(0, 255, (20, 20, 3), np.uint8))
    im.save(out, fmt, icc_profile=big)
    bare, profile = icc.split(out.getvalue())
    assert profile == big and icc.usable(profile) == SRGB
    plain = Image.open(io.BytesIO(bare))
    assert "icc_profile" not in plain.info
    assert np.array_equal(np.asarray(plain), np.asarray(Image.open(io.BytesIO(out.getvalue()))))
