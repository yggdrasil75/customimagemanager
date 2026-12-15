"""! @file
@brief The description contract: MWG reconciliation of a picture's copies (EXIF
ImageDescription, IPTC Caption-Abstract with the Photoshop digest, XMP dc:description),
MWG writes into the blocks a file has, the dispatcher (`metadata.description`) with its
files.description mirror, search and listing rows, and the per-kind homes (video
sidecar, a song's comment, a book's own field)."""
import hashlib
import os
import shutil
import struct
import subprocess

import pytest
from PIL import Image

from modules.metadata import description as D
from modules.metadata import iptc_fields, mwg_sync
from modules.metadata.tests.test_mwg_sync import _embedded, _jpeg

pyexiv2 = pytest.importorskip("pyexiv2")


def _add_digest(path, stale=False):
    """! @brief Add a Photoshop IPTC digest (0x0425) to a JPEG's APP13, as an MWG writer
    leaves it; stale=True stores a digest of other bytes (a legacy edit since)."""
    d = open(path, "rb").read()
    i = 2
    while True:
        marker, seg_len = d[i + 1], struct.unpack(">H", d[i + 2:i + 4])[0]
        if marker == 0xED:
            break
        i += 2 + seg_len
    seg = d[i + 18:i + 2 + seg_len]
    off, size = iptc_fields._ps_blocks(seg, 0, len(seg))[iptc_fields.IPTC_RESOURCE]
    md5 = hashlib.md5(b"other" if stale else seg[off:off + size]).digest()
    blk = b"8BIM" + struct.pack(">H", iptc_fields.DIGEST_RESOURCE) + b"\x00\x00" + struct.pack(">I", 16) + md5
    new = b"Photoshop 3.0\x00" + seg + blk
    open(path, "wb").write(d[:i] + b"\xff\xed" + struct.pack(">H", len(new) + 2) + new + d[i + 2 + seg_len:])


@pytest.fixture
def desc(host):
    return host.get_service("metadata").description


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


# -- reading: the MWG order ------------------------------------------------------------------
def test_exif_wins_over_iptc_and_xmp(jpeg, desc):
    p = jpeg("d_exif.jpg", exif={"Exif.Image.ImageDescription": "from exif"},
             iptc={"Iptc.Application2.Caption": "from iptc"},
             xmp={"Xmp.dc.description": "from xmp"})
    assert mwg_sync.read_description(p) == {"text": "from exif", "source": mwg_sync.EXIF_DESC}
    assert desc.read("d_exif.jpg") == "from exif"


def test_blank_exif_does_not_count(jpeg, desc):
    p = jpeg("d_blank.jpg", exif={"Exif.Image.ImageDescription": "   "},
             xmp={"Xmp.dc.description": "from xmp"})
    assert desc.read(p) == "from xmp"


def test_iptc_wins_without_a_digest(jpeg, desc):
    """No stored digest: a legacy program may have changed IPTC alone, so IPTC wins."""
    p = jpeg("d_nodig.jpg", iptc={"Iptc.Application2.Caption": "legacy edit"},
             xmp={"Xmp.dc.description": "older xmp"})
    assert iptc_fields.digest_state(p)["stored"] is None
    assert desc.read(p) == "legacy edit"


def test_xmp_wins_when_the_digest_matches(jpeg, desc):
    p = jpeg("d_dig.jpg", iptc={"Iptc.Application2.Caption": "short iptc"},
             xmp={"Xmp.dc.description": "the xmp text"})
    _add_digest(p)
    assert iptc_fields.digest_state(p)["match"] is True
    assert desc.read(p) == "the xmp text"


def test_iptc_wins_when_the_digest_is_stale(jpeg, desc):
    p = jpeg("d_stale.jpg", iptc={"Iptc.Application2.Caption": "changed in a legacy app"},
             xmp={"Xmp.dc.description": "the xmp text"})
    _add_digest(p, stale=True)
    assert iptc_fields.digest_state(p)["match"] is False
    assert desc.read(p) == "changed in a legacy app"


def test_truncated_iptc_comes_back_whole_from_xmp(jpeg, desc):
    long_text = "x" * 2500
    p = jpeg("d_trunc.jpg", iptc={"Iptc.Application2.Caption": long_text[:2000]},
             xmp={"Xmp.dc.description": long_text})
    assert desc.read(p) == long_text


def test_xp_comment_is_only_a_fallback(jpeg, desc):
    p = jpeg("d_xp.jpg", exif={"Exif.Image.XPComment": "explorer note", "Exif.Image.Make": "Cam"})
    assert desc.read(p) == "explorer note"
    p2 = jpeg("d_xp2.jpg", exif={"Exif.Image.XPComment": "explorer note"},
              iptc={"Iptc.Application2.Caption": "the caption"})
    assert desc.read(p2) == "the caption"


# -- writing: every block the file has ---------------------------------------------------------
def test_write_creates_the_copies_in_existing_blocks(app, jpeg, desc):
    """MWG (exiftool's EditGroup): EXIF ImageDescription goes into a file with EXIF, IPTC
    Caption-Abstract into one with IPTC, dc:description into its XMP packet."""
    p = jpeg("d_groups.jpg", exif={"Exif.Image.Make": "Cam"},
             iptc={"Iptc.Application2.Keywords": ["k"]}, xmp={"Xmp.dc.subject": ["k"]})
    assert app.update_file("d_groups.jpg", set={"description": "New caption"})["success"]
    exif, iptc, xmp = _embedded(p)
    assert exif["Exif.Image.ImageDescription"] == "New caption"
    assert iptc["Iptc.Application2.Caption"] == "New caption"
    assert xmp["Xmp.dc.description"] == {'lang="x-default"': "New caption"}
    assert "Exif.Image.XPComment" not in exif, "XPComment is only kept where it is"
    assert desc.read(p) == "New caption"


def test_write_refreshes_a_stored_iptc_digest(app, jpeg, desc):
    p = jpeg("d_redig.jpg", exif={"Exif.Image.Make": "Cam"},
             iptc={"Iptc.Application2.Caption": "old"}, xmp={"Xmp.dc.description": "old"})
    _add_digest(p)
    before = iptc_fields.digest_state(p)["stored"]
    assert desc.write("d_redig.jpg", "brand new")["success"]
    st = iptc_fields.digest_state(p)
    assert st["match"] is True and st["stored"] != before, "exiv2's stale digest was refreshed"
    # what other MWG readers see without the sidecar: the same text everywhere
    assert mwg_sync.read_description(p, sidecar=False)["text"] == "brand new"


def test_box_edit_keeps_a_camera_caption(app, jpeg, desc):
    """A sidecar the core makes for boxes is not a reconciled one: the file's own caption
    is still read, and nothing deletes it."""
    p = jpeg("d_cam.jpg", exif={"Exif.Image.ImageDescription": "Harbour at dusk"})
    assert app.update_file("d_cam.jpg", set={"regions": []}, force=True)["success"]
    assert os.path.exists(os.path.splitext(p)[0] + ".xmp")
    assert desc.read(p) == "Harbour at dusk"
    exif, _, _ = _embedded(p)
    assert exif["Exif.Image.ImageDescription"] == "Harbour at dusk"


def test_unchanged_description_rewrites_nothing(app, jpeg):
    """The editor saves the description with every box edit."""
    p = jpeg("d_same.jpg", exif={"Exif.Image.ImageDescription": "same"})
    before = open(p, "rb").read()
    r = app.update_file("d_same.jpg", set={"description": "same"})
    assert r["success"] and "description" not in r["changed"]
    assert open(p, "rb").read() == before
    assert not os.path.exists(os.path.splitext(p)[0] + ".xmp")


def test_editing_one_copy_brings_the_others_along(app, jpeg, desc):
    """The EXIF editor writing ImageDescription is a description edit: the reconciled
    sidecar follows (it would otherwise hide the edit)."""
    p = jpeg("d_exifed.jpg", exif={"Exif.Image.ImageDescription": "first"},
             iptc={"Iptc.Application2.Caption": "first"})
    assert desc.write("d_exifed.jpg", "second")["success"]
    assert app.update_file("d_exifed.jpg", exif={"ImageDescription": "third"})["success"]
    assert desc.read(p) == "third"
    assert desc.image.read_sidecar(p) == "third"
    assert _embedded(p)[1]["Iptc.Application2.Caption"] == "third"
    # clearing it there clears the description (the stale copies don't come back)
    assert app.update_file("d_exifed.jpg", exif={"ImageDescription": None})["success"]
    assert desc.read(p) == ""
    exif, iptc, _ = _embedded(p)
    assert "Exif.Image.ImageDescription" not in exif and "Iptc.Application2.Caption" not in iptc


# -- the dispatcher ------------------------------------------------------------------------------
def test_append_adds_a_paragraph_once(app, jpeg, desc):
    jpeg("d_app.jpg")
    assert desc.write("d_app.jpg", "first")["success"]
    assert desc.append("d_app.jpg", "second")["changed"]
    assert desc.append("d_app.jpg", "second")["changed"] == []
    assert desc.read("d_app.jpg") == "first\n\nsecond"
    assert D.merged("", "x") == "x" and D.merged("a x b", "x") == "a x b"


def test_feature_actions(host, jpeg, desc):
    """Like tags and ratings, the dispatcher's operations are feature actions (on the
    core's annot.description permission), run as the requester."""
    jpeg("d_act.jpg")
    api = host.feature_api("annot.description")
    assert {a["action"] for a in host.feature_actions_for("annot.description")} == \
        {"get", "write", "append", "clear"}
    assert api.write("d_act.jpg", "one")["success"]
    assert api.append("d_act.jpg", "two")["changed"]
    assert api.get("d_act.jpg") == desc.read("d_act.jpg") == "one\n\ntwo"
    assert api.clear("d_act.jpg")["success"] and desc.read("d_act.jpg") == ""


def test_add_on_update_file_points_at_the_service(app, jpeg):
    jpeg("d_add.jpg")
    with pytest.raises(ValueError, match="metadata.description"):
        app.update_file("d_add.jpg", add={"description": "x"})


def test_core_has_no_description_field(app, jpeg):
    p = jpeg("d_core.jpg", exif={"Exif.Image.ImageDescription": "cam"})
    assert "description" not in app.FILE_FIELDS
    assert "description" not in app.read_metadata(p)


def test_mirror_search_and_listing(app, client, upload, desc):
    rel = upload("d_mirror.png", seed=4401)
    try:
        assert desc.write(rel, "zebra crossing at noon")["success"]
        assert desc.get(rel) == "zebra crossing at noon"
        assert desc.get_many([rel, "nope.png"]) == {rel: "zebra crossing at noon"}
        found = client.get("/api/list?q=crossing%20at%20noon").get_json()
        hit = [r for r in found["files"] if r.get("filename") == rel]
        assert hit and hit[0]["description"] == "zebra crossing at noon"
        meta = client.post("/api/metadata", json={"action": "read", "filename": rel}).get_json()
        assert meta["metadata"]["description"] == "zebra crossing at noon"
    finally:
        upload.cleanup()


def test_upload_keeps_the_file_caption(app, upload, desc, tmp_path):
    """An upload without a form description keeps the caption the file carries."""
    src = tmp_path / "cam.jpg"
    Image.new("RGB", (40, 30), (10, 120, 200)).save(src, "JPEG")
    with pyexiv2.Image(str(src)) as img:
        img.modify_exif({"Exif.Image.ImageDescription": "Lighthouse"})
    rel = upload.file(str(src), "d_upcap.jpg")
    try:
        assert desc.read(rel) == "Lighthouse"
        assert desc.get(rel) == "Lighthouse", "indexing fills the mirror"
    finally:
        upload.cleanup()


# -- per-kind homes ------------------------------------------------------------------------------
def test_homes_are_published(host):
    for name in ("video_metadata", "music_metadata", "book_metadata"):
        svc = host.get_service(name)
        if svc is None:
            continue
        for fn in ("applies", "read", "write"):
            assert callable(getattr(svc.description, fn)), (name, fn)


def test_video_description_lives_in_the_sidecar(app, host, desc):
    vm = host.get_service("video_metadata")
    if vm is None or not shutil.which("ffmpeg"):
        pytest.skip("video_metadata off or no ffmpeg")
    rel = "d_clip.mp4"
    ap = os.path.join(app.MEDIA_DIR, rel)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=32x32:d=1",
                    "-metadata", "description=from the container", ap], check=True)
    try:
        assert desc.home(rel) is vm.description
        if shutil.which("ffprobe"):
            assert desc.read(rel) == "from the container"
        assert app.update_file(rel, set={"description": "my clip"})["success"]
        assert desc.read(rel) == "my clip"
        assert desc.image.read_sidecar(ap) == "my clip"
        assert desc.write(rel, "")["success"] and desc.read(rel) == ""
    finally:
        for f in (ap, os.path.splitext(ap)[0] + ".xmp"):
            try:
                os.remove(f)
            except OSError:
                pass


def test_song_description_is_its_comment(app, host, desc):
    mm = host.get_service("music_metadata")
    if mm is None or not shutil.which("ffmpeg"):
        pytest.skip("music_metadata off or no ffmpeg")
    rel = "d_song.mp3"
    ap = os.path.join(app.MEDIA_DIR, rel)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1", ap], check=True)
    try:
        assert desc.home(rel) is mm.description
        assert desc.write(rel, "live take")["success"]
        assert mm.read_tags(ap)["comment"] == "live take"
        assert desc.read(rel) == "live take"
    finally:
        host.emit("file.deleted", rel_path=rel)
        for f in (ap, os.path.splitext(ap)[0] + ".xmp"):
            try:
                os.remove(f)
            except OSError:
                pass


def test_book_description_is_its_own_field(app, host, desc):
    bm = host.get_service("book_metadata")
    if bm is None:
        pytest.skip("book_metadata off")
    from modules.book_metadata import book_meta_read as bmr
    from modules.book_metadata.tests.test_book_meta_formats import _epub
    rel = "d_book.epub"
    p = _epub(os.path.join(app.MEDIA_DIR, rel), title="Desc Book")
    try:
        assert desc.home(rel) is bm.description
        assert desc.write(rel, "A sea story.")["success"]
        assert bmr.read_metadata(p, "epub")["description"] == "A sea story."
        assert desc.read(rel) == "A sea story."
    finally:
        db = app.module_host.db()
        db.execute("DELETE FROM books WHERE rel_path=?", (rel,)) if db.execute(
            "SELECT name FROM sqlite_master WHERE name='books'").fetchone() else None
        db.commit()
        for ext in (".epub", ".xmp"):
            try:
                os.remove(os.path.splitext(p)[0] + ext)
            except OSError:
                pass


# -- the sidecar as the one home -------------------------------------------------------------------
def test_a_box_sidecar_falls_through_to_the_file(app, jpeg, desc):
    """A sidecar without dc:description (only boxes) says nothing about the description."""
    p = jpeg("d_fall.jpg", iptc={"Iptc.Application2.Caption": "from iptc"})
    assert app.update_file("d_fall.jpg", set={"regions": []}, force=True)["success"]
    assert desc.read(p) == "from iptc"


def test_a_cleared_description_stays_cleared_through_a_rewrite(app, jpeg, desc, monkeypatch):
    """The embedded copy can't be cleared (MWG sync off): the blank dc:description keeps
    it from coming back, also after the core rewrites the whole sidecar."""
    monkeypatch.setitem(app.state, "metadata_mwg_sync", False)
    p = jpeg("d_blankkeep.jpg", exif={"Exif.Image.ImageDescription": "stale"})
    assert desc.write("d_blankkeep.jpg", "")["success"]
    assert desc.read(p) == "" and desc.image.read_sidecar(p) == ""
    assert app.update_file("d_blankkeep.jpg", set={"regions": []}, force=True)["success"]
    assert desc.read(p) == "", "the rewrite carried the blank dc:description"
    assert _embedded(p)[0]["Exif.Image.ImageDescription"] == "stale"


def test_indexing_adopts_the_file_caption_into_the_sidecar(app, jpeg, desc):
    p = jpeg("d_adopt.jpg", exif={"Exif.Image.ImageDescription": "Harbour"})
    before = open(p, "rb").read()
    assert app._index_file("d_adopt.jpg", force=True)
    assert desc.image.read_sidecar(p) == "Harbour"
    assert desc.get("d_adopt.jpg") == "Harbour"
    assert open(p, "rb").read() == before, "the media file is not touched"


# -- legacy metadata adopted into the sidecar ------------------------------------------------------
def _side(p):
    with pyexiv2.Image(os.path.splitext(p)[0] + ".xmp") as img:
        return img.read_xmp()


def test_index_pulls_iptc_exif_and_xp_into_the_sidecar(app, jpeg):
    p = jpeg("d_legacy.jpg",
             exif={"Exif.Image.Artist": "Ann", "Exif.Image.Copyright": "(c) Ann",
                   "Exif.Image.XPTitle": "Pier", "Exif.Image.XPKeywords": "sea;dusk",
                   "Exif.Image.Make": "Canon"},
             iptc={"Iptc.Application2.City": "Erie", "Iptc.Application2.Headline": "Evening",
                   "Iptc.Application2.Keywords": ["harbour"]})
    before = open(p, "rb").read()
    assert app._index_file("d_legacy.jpg", force=True)
    x = _side(p)
    assert x["Xmp.photoshop.City"] == "Erie" and x["Xmp.photoshop.Headline"] == "Evening"
    assert x["Xmp.dc.creator"] == ["Ann"] and "(c) Ann" in str(x["Xmp.dc.rights"])
    assert "Pier" in str(x["Xmp.dc.title"])
    assert x["Xmp.dc.subject"] == ["harbour", "sea", "dusk"]
    assert "Xmp.tiff.Make" not in x, "technical EXIF stays in EXIF"
    assert open(p, "rb").read() == before, "the media file is not touched"


def test_embedded_packet_becomes_the_sidecar(app, jpeg):
    p = jpeg("d_packet.jpg", xmp={"Xmp.xmp.Label": "Red", "Xmp.dc.description": "packet text"})
    assert app._index_file("d_packet.jpg", force=True)
    x = _side(p)
    assert x["Xmp.xmp.Label"] == "Red" and "packet text" in str(x["Xmp.dc.description"])


def test_reindex_keeps_app_edits_and_takes_outside_edits(app, jpeg, desc):
    p = jpeg("d_reidx.jpg", iptc={"Iptc.Application2.City": "Erie", "Iptc.Application2.Headline": "Old"})
    assert app._index_file("d_reidx.jpg", force=True)
    # an app edit of one adopted field, and a clear of another
    assert app.update_file("d_reidx.jpg", xmp={"Xmp.photoshop.City": "Buffalo",
                                               "Xmp.photoshop.Headline": None})["success"]
    assert app._index_file("d_reidx.jpg", force=True)
    x = _side(p)
    assert x["Xmp.photoshop.City"] == "Buffalo" and "Xmp.photoshop.Headline" not in x
    # another program edits the file's IPTC: that edit comes through
    with pyexiv2.Image(p) as img:
        img.modify_iptc({"Iptc.Application2.City": "Toledo"})
    assert app._index_file("d_reidx.jpg", force=True)
    assert _side(p)["Xmp.photoshop.City"] == "Toledo"
