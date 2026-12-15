"""! @file
@brief The sidecar packet (sidecar.py): each built-in part and the albums part (which
the albums module registers) round-trips through write and read, properties no part owns
are carried over (mwg-coll too while no albums part is registered), the write is atomic,
and the regions normalizer / regions merger / after-write hooks are invoked. Runs on plain
files in a temp folder with the hooks the core registered set aside (no app needed)."""
import os

import pytest

from modules.metadata import mwg_fields, mwg_sync, sidecar, xmp_export, xmp_import

pytest.importorskip("pyexiv2")


def _box(**kw):
    b = {"class_name": "person", "cx": .5, "cy": .5, "w": .4, "h": .8,
         "confirmed": False, "region_tags": [], "region_description": ""}
    b.update(kw)
    return b


@pytest.fixture
def pic(tmp_path, monkeypatch):
    """! @brief A media path in a temp folder (the file itself is never read), with the
    hooks emptied for the test."""
    monkeypatch.setattr(sidecar, "_normalizers", {})
    monkeypatch.setattr(sidecar, "_after_write", {})
    monkeypatch.setattr(sidecar, "_merger", [None])
    monkeypatch.setattr(sidecar, "_converter", [None])
    monkeypatch.setattr(sidecar, "_dims", [None])
    # the parts as the albums module leaves them (whether or not an app was imported)
    monkeypatch.setattr(sidecar, "_parts", {**{n: p for n, p in sidecar._parts.items()
                                               if n in sidecar.BUILTIN_PARTS}})
    sidecar.register_part(sidecar.albums_part())
    p = tmp_path / "a.jxl"
    p.write_bytes(b"")
    return str(p)


_VALUES = {
    "analysis": {"caption": "a cat", "score": [1, 2.5], "u": "\u00e9"},
    "flag": {"delete": True, "reason": "blurry"},
    "pose": {"people": [{"keypoints": [{"x": .5, "y": .5, "v": .9}] * 3}]},
    "anim_delays": {"delays_ms": [100, 40], "duration_ms": 140, "n_frames": 2},
    "page_count": 24,
    "albums": ["Trip", "Cats & Dogs"],
}


def test_builtin_parts_in_packet_order(pic):
    assert [p.name for p in sidecar.parts()] == [
        "regions", "analysis", "flag", "pose", "anim_delays", "page_count", "albums"]
    assert sidecar.BUILTIN_PARTS == {"regions", "analysis", "flag", "pose", "anim_delays", "page_count"}


def test_collections_are_foreign_without_the_albums_part(pic):
    """With the albums module off nothing owns mwg-coll: an existing Collections bag is
    carried over verbatim by every rewrite, and read_metadata has no albums."""
    sidecar.write(pic, {"albums": ["Keep me"]})
    sidecar.unregister_part("albums")
    assert "albums" not in sidecar.read_metadata(pic)
    sidecar.write(pic, {"regions": [_box()], "albums": ["ignored"]})
    side = open(sidecar.sidecar_path(pic), encoding="utf-8").read()
    assert "Keep me" in side and "ignored" not in side and side.count("</mwg-coll:Collections>") == 1
    sidecar.register_part(sidecar.albums_part())
    assert sidecar.read_field(pic, "albums") == ["Keep me"]


@pytest.mark.parametrize("name", sorted(_VALUES))
def test_part_round_trip(pic, name):
    out = sidecar.write(pic, {name: _VALUES[name]})
    assert out is not None and out[name] == _VALUES[name]
    assert sidecar.read_field(pic, name) == _VALUES[name]
    # and through the sidecar path itself
    assert sidecar.read_field(sidecar.sidecar_path(pic), name) == _VALUES[name]


def test_regions_round_trip(pic):
    regions = [_box(), _box(class_name="face", cx=.3, cy=.3, w=.1, h=.1,
                            region_name="jill", region_tags=["smile"])]
    sidecar.write(pic, {"regions": regions})
    assert all(isinstance(r["uuid"], str) for r in regions)   # filled in on the caller's dicts
    back = sidecar.read_field(pic, "regions")
    assert {r["uuid"] for r in back} == {r["uuid"] for r in regions}
    face = next(r for r in back if r["region_type"] == "face")
    assert face["region_name"] == "jill" and face["region_tags"][0]["tag"] == "smile"


def test_read_metadata_shape(pic):
    sidecar.write(pic, dict(_VALUES, regions=[_box()]))
    m = sidecar.read_metadata(pic)
    assert set(m) == set(sidecar._empty_metadata())
    assert m["analysis"] == _VALUES["analysis"] and m["flag"] == _VALUES["flag"]
    assert m["pose"] == _VALUES["pose"] and m["albums"] == _VALUES["albums"]
    assert m["page_count"] == 24 and len(m["regions"]) == 1
    assert set(sidecar.read_metadata(pic + ".missing.jxl")) == set(m)


def test_none_keeps_and_resolve_rules(pic):
    sidecar.write(pic, dict(_VALUES))
    out = sidecar.write(pic, {"regions": []})
    for k, v in _VALUES.items():
        assert out[k] == v and sidecar.read_field(pic, k) == v
    # a pose without people keeps; {"clear": True} drops; a cleared flag is not written
    sidecar.write(pic, {"pose": {"people": []}})
    assert sidecar.read_field(pic, "pose") == _VALUES["pose"]
    sidecar.write(pic, {"pose": {"clear": True}, "flag": {"delete": False, "reason": ""},
                        "albums": []})
    assert sidecar.read_field(pic, "pose") is None
    assert sidecar.read_field(pic, "flag") is None
    assert sidecar.read_field(pic, "albums") == []


def test_mm_attribute_form_reads(pic):
    """! @brief exiv2 writes mm:* back as attributes after any patch: still read."""
    raw = sidecar.b64_json({"k": 1})
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write('<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
                '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
                'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                f'<rdf:Description rdf:about="" xmlns:zz="{sidecar.MM_URI}" zz:analysis="{raw}"/>'
                '</rdf:RDF></x:xmpmeta><?xpacket end="w"?>')
    # another prefix bound to the mm URI reads under Xmp.mm.* too
    assert sidecar.read_field(pic, "analysis") == {"k": 1}


_FOREIGN = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/"
  xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:prism="{prism}" xmlns:mm="{mm}"
  xmp:Rating="4" prism:Genre="comic" mm:flag="{flag}">
<dc:subject><rdf:Bag><rdf:li>cat</rdf:li><rdf:li>dog</rdf:li></rdf:Bag></dc:subject>
<dc:description><rdf:Alt><rdf:li xml:lang="x-default">hello</rdf:li></rdf:Alt></dc:description>
<prism:PageCount>3</prism:PageCount>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def test_foreign_properties_carried(pic):
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write(_FOREIGN.format(prism=sidecar.PRISM_URI, mm=sidecar.MM_URI,
                                flag=sidecar.b64_json({"delete": True, "reason": "x"})))
    out = sidecar.write(pic, {"regions": [_box()], "page_count": 7})
    assert out["flag"] == {"delete": True, "reason": "x"}         # kept (None), rebuilt once
    xmp = xmp_import.resolve_xmp(pic)[0]
    assert xmp.get("Xmp.dc.subject") == ["cat", "dog"]
    assert "hello" in str(xmp.get("Xmp.dc.description"))
    assert str(xmp.get("Xmp.xmp.Rating")) == "4" and xmp.get("Xmp.prism.Genre")
    assert str(xmp.get("Xmp.prism.PageCount")) == "7"
    text = open(sidecar.sidecar_path(pic), encoding="utf-8").read()
    assert text.count("<prism:PageCount>") == 1 and text.count("<mm:flag>") == 1
    assert "mm:flag=" not in text


def test_property_patch_and_part_rewrite_interleave(pic):
    """The two writers of a sidecar: a property patch (xmp_export.write_xmp, what
    update_file(xmp=) / metadata.write run) and a whole-packet rewrite of the parts
    (sidecar.write, what update_file(set=) runs). Each keeps what the other wrote, in
    either order, including a patch that deletes a property or replaces a bag."""
    regions = [_box(), _box(class_name="face", cx=.3, cy=.3, w=.1, h=.1)]
    values = dict(_VALUES, regions=regions)
    assert sidecar.write(pic, values) is not None
    # a part rewrite, then a patch: every part survives the patch
    res = xmp_export.write_xmp(pic, {"Xmp.dc.title": "T1", "Xmp.xmp.Rating": "3",
                                     "Xmp.dc.subject": ["cat", "dog"]})
    assert res["success"] and res["target"] == sidecar.sidecar_path(pic)

    def parts_kept():
        assert [r["class_name"] for r in sidecar.read_field(pic, "regions")] == ["person", "face"]
        for k, v in values.items():
            if k != "regions":
                assert sidecar.read_field(pic, k) == v, k

    def patch_kept(**want):
        x = xmp_import.resolve_xmp(pic)[0]
        for k, v in want.items():
            got = x.get(k)
            assert (v in str(got)) if v is not None else got is None, (k, got)

    parts_kept()
    patch_kept(**{"Xmp.dc.title": "T1", "Xmp.xmp.Rating": "3", "Xmp.dc.subject": "dog"})
    # a patch, then a part rewrite: the patch is carried over (foreign_xml)
    assert sidecar.write(pic, {"page_count": 9, "regions": regions}) is not None
    values["page_count"] = 9
    patch_kept(**{"Xmp.dc.title": "T1", "Xmp.xmp.Rating": "3", "Xmp.dc.subject": "dog"})
    parts_kept()
    # a deleting patch and a replaced bag (both cut from the packet) keep the parts
    res = xmp_export.write_xmp(pic, {"Xmp.xmp.Rating": None, "Xmp.dc.subject": ["owl"]})
    assert res["success"]
    patch_kept(**{"Xmp.dc.title": "T1", "Xmp.xmp.Rating": None, "Xmp.dc.subject": "owl"})
    parts_kept()
    # and once more round: the rewritten packet holds each part once
    assert sidecar.write(pic, {"albums": ["Only"]}) is not None
    patch_kept(**{"Xmp.dc.title": "T1", "Xmp.dc.subject": "owl"})
    text = open(sidecar.sidecar_path(pic), encoding="utf-8").read()
    assert text.count("</mwg-rs:Regions>") == 1 and text.count("</mwg-coll:Collections>") == 1
    assert sidecar.read_field(pic, "albums") == ["Only"]
    assert len(sidecar.read_field(pic, "regions")) == 2


def test_atomic_write(pic, monkeypatch):
    sidecar.write(pic, {"albums": ["Keep"]})
    side = sidecar.sidecar_path(pic)
    before = open(side, encoding="utf-8").read()

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(sidecar.os, "replace", boom)
    errors = []
    assert sidecar.write(pic, {"albums": ["Gone"]},
                         on_error=lambda fp, e: errors.append((fp, str(e)))) is None
    assert errors == [(pic, "disk full")]
    assert open(side, encoding="utf-8").read() == before          # old packet intact
    assert [f for f in os.listdir(os.path.dirname(side)) if f.endswith(".tmp")] == []


def test_hooks_invoked(pic):
    calls = []

    def settle(fp, regions):
        calls.append(("norm", fp, len(regions)))
        for r in regions:
            r["class_name"] = "settled"
        return regions
    sidecar.register_regions_normalizer("t_settle", settle)
    sidecar.register_regions_normalizer("t_side", lambda fp, regions: calls.append(("side",)))
    sidecar.register_after_write("t_after", lambda fp, v: calls.append(("after", v["albums"])))
    out = sidecar.write(pic, {"regions": [_box()], "albums": ["A"]})
    assert calls == [("norm", pic, 1), ("side",), ("after", ["A"])]
    assert out["regions"][0]["class_name"] == "settled"

    # a mirror runs the hooks itself, inside its transaction
    seen = []

    def mirror(fp, values, after):
        seen.append("begin")
        after()
        seen.append("commit")
    calls.clear()
    sidecar.write(pic, {"albums": ["B"]}, mirror=mirror)
    assert seen == ["begin", "commit"] and ("after", ["B"]) in calls

    # the merger folds the region sources on read
    got = []
    sidecar.set_regions_merger(lambda *src: got.append(len(src)) or [r for s in src for r in s or []])
    assert len(sidecar.read_metadata(pic)["regions"]) == 1 and got == [4]


def test_register_part(pic):
    uri = "https://example.invalid/ns/test/"
    p = sidecar.Part("t_note", ((uri, "Note"),),
                     lambda v: v.get("Xmp.tnote.Note"),
                     lambda v: ((f"<tnote:Note>{v}</tnote:Note>", f' xmlns:tnote="{uri}"')
                                if v else ("", "")))
    sidecar.register_part(p)
    try:
        sidecar.write(pic, {"t_note": "hi"})
        assert sidecar.read_field(pic, "t_note") == "hi"
        sidecar.write(pic, {"albums": ["X"]})                       # kept by its part
        assert open(sidecar.sidecar_path(pic), encoding="utf-8").read().count("Note>hi<") == 1
    finally:
        sidecar._parts.pop("t_note", None)


def test_region_desc_json_roundtrip():
    r = _box(class_name="girl", region_type="Full body", region_description="d",
             region_tags=["a", "?b"])
    desc, tags, cls = mwg_fields.region_desc_from_json(mwg_fields.region_desc_to_json(r))
    assert desc == "d" and cls == "girl"
    assert [t["tag"] for t in tags] == ["a", "?b"] and not tags[0]["generated"]
    # type==class -> class not duplicated in the JSON
    assert mwg_fields.region_desc_from_json(
        mwg_fields.region_desc_to_json(_box(region_type="person")))[2] == ""
    assert mwg_fields.region_desc_from_json("not json")[0] == "not json"
    assert mwg_fields.region_desc_from_json("") == ("", [], "")


def test_legacy_iptc_regions():
    xmp = {"Xmp.iptcExt.ImageRegion[1]/iptcExt:RegionBoundary/iptcExt:RbX": "0.1",
           "Xmp.iptcExt.ImageRegion[1]/iptcExt:RegionBoundary/iptcExt:RbY": "0.2",
           "Xmp.iptcExt.ImageRegion[1]/iptcExt:RegionBoundary/iptcExt:RbW": "0.2",
           "Xmp.iptcExt.ImageRegion[1]/iptcExt:RegionBoundary/iptcExt:RbH": "0.4",
           "Xmp.iptcExt.ImageRegion[1]/iptcExt:Name": "dog"}
    (r,) = xmp_import.parse_legacy_iptc_regions(xmp)
    assert r["class_name"] == "dog" and r["confirmed"]
    assert abs(r["cx"] - .2) < 1e-9 and abs(r["cy"] - .4) < 1e-9


_IR = "Iptc4xmpExt"
_IPTC_PACKET = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
  xmlns:exif="http://ns.adobe.com/exif/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/"
  exif:PixelXDimension="200" exif:PixelYDimension="100">
<dc:subject><rdf:Bag><rdf:li>kept</rdf:li></rdf:Bag></dc:subject>
<Iptc4xmpExt:ImageRegion><rdf:Bag>{items}</rdf:Bag></Iptc4xmpExt:ImageRegion>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def _ir(boundary, name=None, rid=None):
    """! @brief One ImageRegion item as another program writes it (Iptc4xmpExt prefix,
    lower-case rb* names, Name as a lang-alt)."""
    b = "".join(f"<{_IR}:{k}>{v}</{_IR}:{k}>" for k, v in boundary.items())
    extra = f"<{_IR}:rId>{rid}</{_IR}:rId>" if rid else ""
    if name:
        extra += (f'<{_IR}:Name><rdf:Alt><rdf:li xml:lang="x-default">{name}</rdf:li>'
                  f"</rdf:Alt></{_IR}:Name>")
    return (f'<rdf:li rdf:parseType="Resource"><{_IR}:RegionBoundary rdf:parseType="Resource">'
            f"{b}</{_IR}:RegionBoundary>{extra}</rdf:li>")


def _vertices(pts):
    """! @brief rbVertices of a polygon."""
    lis = "".join(f'<rdf:li rdf:parseType="Resource"><{_IR}:rbX>{x}</{_IR}:rbX>'
                  f"<{_IR}:rbY>{y}</{_IR}:rbY></rdf:li>" for x, y in pts)
    return f"<rdf:Seq>{lis}</rdf:Seq>"


_ITEMS = [
    _ir({"rbShape": "rectangle", "rbUnit": "relative", "rbX": .1, "rbY": .2, "rbW": .2, "rbH": .4},
        name="dog"),
    _ir({"rbShape": "rectangle", "rbUnit": "pixel", "rbX": 100, "rbY": 50, "rbW": 50, "rbH": 25},
        name="Jill", rid="unconfirmed"),
    _ir({"rbShape": "polygon", "rbUnit": "relative",
         "rbVertices": _vertices([(.6, .1), (.9, .2), (.7, .4)])}, name="kite"),
    _ir({"rbShape": "circle", "rbUnit": "relative", "rbX": .5, "rbY": .8, "rbRx": .05}),
]


def _write_iptc(pic, items=_ITEMS):
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write(_IPTC_PACKET.format(items="".join(items)))


def _approx(r, cx, cy, w, h):
    return all(abs(r[k] - v) < 1e-6 for k, v in zip(("cx", "cy", "w", "h"), (cx, cy, w, h)))


def test_legacy_iptc_shapes_and_units(pic):
    _write_iptc(pic)
    regs = xmp_import.parse_legacy_iptc_regions(xmp_import.resolve_xmp(pic)[0], (200, 100))
    dog, jill, kite, circle = regs
    assert dog["class_name"] == "dog" and dog["confirmed"] and _approx(dog, .2, .4, .2, .4)
    # pixels over the 200 x 100 image
    assert jill["class_name"] == "Jill" and not jill["confirmed"] and _approx(jill, .625, .625, .25, .25)
    # a polygon: its bounds, the outline kept
    assert _approx(kite, .75, .25, .3, .3) and kite["polygon"] == [[.6, .1], [.9, .2], [.7, .4]]
    # a circle: the radius is relative to the width, so twice as tall on a 2:1 image
    assert circle["class_name"] == "object" and _approx(circle, .5, .8, .1, .2)
    # without the size a pixel region can't be placed; a circle assumes a square
    regs = xmp_import.parse_legacy_iptc_regions(xmp_import.resolve_xmp(pic)[0])
    assert [r["class_name"] for r in regs] == ["dog", "kite", "object"]
    assert _approx(regs[2], .5, .8, .1, .1)


def test_legacy_iptc_size_from_packet_or_provider(pic, monkeypatch):
    _write_iptc(pic)
    # the packet's exif:PixelXDimension / PixelYDimension
    jill = sidecar.read_metadata(pic)["regions"][1]
    assert _approx(jill, .625, .625, .25, .25)
    # a registered provider (the boxes module's displayed size) wins
    monkeypatch.setattr(sidecar, "_dims", [lambda fp: (400, 200)])
    assert _approx(sidecar.read_metadata(pic)["regions"][1], .3125, .3125, .125, .125)


def _side(pic):
    return open(sidecar.sidecar_path(pic), encoding="utf-8").read()


def _exact(item, written):
    """! @brief A legacy converter for these tests: an item is converted when the written list
    holds an exact copy of it (the boxes module's converter also takes near copies)."""
    return any(sidecar.same_region(item, w) for w in written or [])


def test_legacy_iptc_converted_on_regions_write(pic):
    """! @brief A write that leaves the regions alone carries iptcExt:ImageRegion over
    verbatim; a regions write converts it to mwg-rs and drops it, every item having
    converted losslessly: names, confirmed state, boxes and outlines kept, in order."""
    sidecar.set_legacy_converter(_exact)
    _write_iptc(pic, _ITEMS[:3])
    before = sidecar.read_metadata(pic)["regions"]
    assert len(before) == 3
    sidecar.write(pic, {"albums": ["Trip"]})              # a write that leaves regions alone
    text = _side(pic)
    assert "ImageRegion" in text and "mwg-rs:Regions" not in text
    assert "<rdf:li>kept</rdf:li>" in text                 # other properties carried
    assert len(sidecar.read_metadata(pic)["regions"]) == 3
    sidecar.write(pic, {"regions": sidecar.read_metadata(pic)["regions"]})
    text = _side(pic)
    assert "ImageRegion" not in text and "mwg-rs:Regions" in text
    after = sidecar.read_metadata(pic)["regions"]
    assert [(r["class_name"], r["confirmed"]) for r in after] == \
        [(r["class_name"], r["confirmed"]) for r in before]
    for a, b in zip(after, before):
        assert _approx(a, b["cx"], b["cy"], b["w"], b["h"])
    flat = [c for pt in after[2]["polygon"] for c in pt]
    assert flat == pytest.approx([.6, .1, .9, .2, .7, .4])
    # a second rewrite changes nothing
    sidecar.write(pic, {"regions": after})
    assert len(sidecar.read_metadata(pic)["regions"]) == 3


# A pixel region whose image size is unknown (no packet size,
# no provider) with a PersonInImage mwg-rs can't hold.
_R1_PACKET = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/">
<Iptc4xmpExt:ImageRegion><rdf:Bag><rdf:li rdf:parseType="Resource"><Iptc4xmpExt:RegionBoundary rdf:parseType="Resource">
<Iptc4xmpExt:rbShape>rectangle</Iptc4xmpExt:rbShape><Iptc4xmpExt:rbUnit>pixel</Iptc4xmpExt:rbUnit><Iptc4xmpExt:rbX>100</Iptc4xmpExt:rbX><Iptc4xmpExt:rbY>50</Iptc4xmpExt:rbY><Iptc4xmpExt:rbW>50</Iptc4xmpExt:rbW><Iptc4xmpExt:rbH>25</Iptc4xmpExt:rbH>
</Iptc4xmpExt:RegionBoundary><Iptc4xmpExt:Name><rdf:Alt><rdf:li xml:lang="x-default">Jill</rdf:li></rdf:Alt></Iptc4xmpExt:Name>
<Iptc4xmpExt:PersonInImage>Jill Doe</Iptc4xmpExt:PersonInImage></rdf:li></rdf:Bag></Iptc4xmpExt:ImageRegion>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def test_unparsed_legacy_region_survives_every_rewrite(pic):
    """! @brief An item the parser can't place (pixels, no image
    size) and its unmapped PersonInImage stay in the sidecar through an unrelated write
    and through a regions write."""
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write(_R1_PACKET)
    assert sidecar.read_metadata(pic)["regions"] == []
    assert sidecar.write(pic, {"analysis": {"x": 1}}) is not None
    assert "ImageRegion" in _side(pic) and "Jill Doe" in _side(pic)
    assert sidecar.write(pic, {"regions": [_box(class_name="cat")]}) is not None
    text = _side(pic)
    assert "ImageRegion" in text and "Jill Doe" in text and "mwg-rs:Regions" in text
    # once the size is known it reads, folded in once
    sidecar.set_dims_provider(lambda fp: (200, 100))
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["cat", "Jill"]


@pytest.mark.parametrize("item", [
    # a field mwg-rs can't hold
    _ir({"rbShape": "rectangle", "rbUnit": "relative", "rbX": .1, "rbY": .2, "rbW": .2, "rbH": .4},
        name="Jill")[:-len("</rdf:li>")] + f"<{_IR}:PersonInImage>Jill Doe</{_IR}:PersonInImage></rdf:li>",
    _ir({"rbShape": "rectangle", "rbUnit": "relative", "rbX": .1, "rbY": .2, "rbW": .2, "rbH": .4},
        name="Jill")[:-len("</rdf:li>")] + (f"<{_IR}:rRole><rdf:Bag><rdf:li rdf:parseType=\"Resource\">"
                                            f"<{_IR}:Identifier>x:main</{_IR}:Identifier></rdf:li></rdf:Bag>"
                                            f"</{_IR}:rRole></rdf:li>"),
    # an rId that is an identifier, not this app's "unconfirmed"
    _ir({"rbShape": "rectangle", "rbUnit": "relative", "rbX": .1, "rbY": .2, "rbW": .2, "rbH": .4},
        name="Jill", rid="face-7"),
    # a circle (written as its bounding box) and a shape the parser does not know
    _ir({"rbShape": "circle", "rbUnit": "relative", "rbX": .5, "rbY": .5, "rbRx": .05}, name="Jill"),
    _ir({"rbShape": "ellipse", "rbUnit": "relative", "rbX": .1, "rbY": .2, "rbW": .2, "rbH": .4},
        name="Jill"),
], ids=["PersonInImage", "rRole", "rId", "circle", "unknown-shape"])
def test_legacy_region_with_what_mwg_cant_hold_is_kept(pic, item):
    """! @brief A regions write keeps an ImageRegion property verbatim when an item of it
    did not convert losslessly; reads fold it into the written region, so it shows once."""
    sidecar.set_legacy_converter(_exact)
    _write_iptc(pic, [_ITEMS[0], item])
    before = sidecar.read_metadata(pic)["regions"]
    sidecar.write(pic, {"regions": before})
    text = _side(pic)
    assert "ImageRegion" in text and "Jill" in text and "mwg-rs:Regions" in text
    assert _side(pic).count(f"<{_IR}:rbShape>") == 2
    after = sidecar.read_metadata(pic)["regions"]
    assert [r["class_name"] for r in after] == [r["class_name"] for r in before]


def test_legacy_region_kept_when_not_in_the_written_list(pic, monkeypatch):
    """! @brief A legacy item that was shown and is missing from the written list was deleted:
    its property goes once every other item converted. A renamed item the converter does not
    take keeps the property, and the renamed copy (same box) hides it on read. A check that
    fails keeps the property."""
    sidecar.set_legacy_converter(_exact)
    _write_iptc(pic, _ITEMS[:2])
    regs = sidecar.read_metadata(pic)["regions"]
    sidecar.write(pic, {"regions": regs[:1]})                         # Jill deleted
    assert "ImageRegion" not in _side(pic)
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["dog"]
    _write_iptc(pic, _ITEMS[:2])
    sidecar.write(pic, {"regions": [regs[0], dict(regs[1], class_name="Jane")]})
    assert "ImageRegion" in _side(pic)
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["dog", "Jane"]

    def boom(*a, **k):
        raise ValueError("bad packet")
    monkeypatch.setattr(xmp_import, "legacy_region_items", boom)
    sidecar.write(pic, {"regions": sidecar.read_metadata(pic)["regions"]})
    assert "ImageRegion" in _side(pic)


def test_default_merger_removes_exact_duplicates_only(pic):
    """! @brief Without a registered merger (the boxes module off) the sources are listed in
    turn and a region of a later source in exactly the place (box, outline) of an earlier
    source's is left out, whatever its name: overlap merging is the boxes module's."""
    a, b = _box(cx=.2, w=.1, h=.1), _box(cx=.7, w=.1, h=.1)
    out = sidecar.merge_regions([a], [dict(a, class_name="Bob"), dict(a, cx=.21), b], [], [dict(b)])
    assert [r["cx"] for r in out] == [.2, .21, .7]
    assert out[0]["class_name"] == "person"
    assert len(sidecar.merge_regions([a, dict(a)])) == 2          # within one source both stay
    poly = dict(a, polygon=[[.15, .15], [.25, .15], [.2, .25]])
    assert len(sidecar.merge_regions([a], [poly])) == 2           # an outline makes it another place


# An mwg-rs region and a slightly shifted IPTC copy of it.
_R2_PACKET = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
  xmlns:mwg-rs="http://www.metadataworkinggroup.com/schemas/regions/" xmlns:stArea="http://ns.adobe.com/xmp/sType/Area#">
<mwg-rs:Regions rdf:parseType="Resource"><mwg-rs:RegionList><rdf:Bag>
 <rdf:li><rdf:Description mwg-rs:Name="Ann" mwg-rs:Type="Face">
  <mwg-rs:Area stArea:x="0.5" stArea:y="0.5" stArea:w="0.2" stArea:h="0.2" stArea:unit="normalized"/>
 </rdf:Description></rdf:li></rdf:Bag></mwg-rs:RegionList></mwg-rs:Regions>
<Iptc4xmpExt:ImageRegion><rdf:Bag><rdf:li rdf:parseType="Resource"><Iptc4xmpExt:RegionBoundary rdf:parseType="Resource">
<Iptc4xmpExt:rbShape>rectangle</Iptc4xmpExt:rbShape><Iptc4xmpExt:rbUnit>relative</Iptc4xmpExt:rbUnit><Iptc4xmpExt:rbX>0.401</Iptc4xmpExt:rbX><Iptc4xmpExt:rbY>0.401</Iptc4xmpExt:rbY><Iptc4xmpExt:rbW>0.2</Iptc4xmpExt:rbW><Iptc4xmpExt:rbH>0.2</Iptc4xmpExt:rbH>
</Iptc4xmpExt:RegionBoundary><Iptc4xmpExt:Name><rdf:Alt><rdf:li xml:lang="x-default">Ann</rdf:li></rdf:Alt></Iptc4xmpExt:Name></rdf:li></rdf:Bag></Iptc4xmpExt:ImageRegion>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def test_defaults_without_the_boxes_module(pic):
    """! @brief No module hooks: a near-duplicate legacy copy is kept in
    its legacy home and reads beside the mwg-rs region (no merger folds it), and a regions
    write never makes it a second mwg-rs region; an oriented box handed in with an angle
    keeps its rotation as cim:Angle (no settle_obb normalizer: the boxes module's)."""
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write(_R2_PACKET)
    assert len(sidecar.read_metadata(pic)["regions"]) == 2
    sidecar.write(pic, {})
    sidecar.write(pic, {"regions": sidecar.read_metadata(pic)["regions"]})
    assert len(sidecar.read_metadata(pic)["regions"]) == 2
    assert _side(pic).count("<mwg-rs:Area") == 1 and "ImageRegion" in _side(pic)
    sidecar.set_dims_provider(lambda fp: (1000, 500))
    regs = sidecar.read_metadata(pic)["regions"]
    sidecar.write(pic, {"regions": regs + [_box(class_name="ship", cx=.5, cy=.5, w=.4, h=.1, angle=.7)]})
    got = sidecar.read_metadata(pic)["regions"]
    # the order the client saw: the legacy copy before the appended box is written to
    # mwg-rs with it (its legacy home converted losslessly)
    assert [r.get("region_name") or r["class_name"] for r in got] == ["Ann", "Ann", "ship"]
    ship = got[2]
    assert ship["angle"] == pytest.approx(.7) and "obb" not in ship
    assert (ship["cx"], ship["w"]) == (.5, .4)
    assert _side(pic).count("<mwg-rs:Area") == 3 and "ImageRegion" not in _side(pic)


def test_legacy_items_stay_home_without_a_converter(pic):
    """! @brief Without a legacy converter, legacy items exactly as read at the tail of the
    written list stay in their home and out of mwg-rs; the indices the client holds still
    hold after the write."""
    _write_iptc(pic, _ITEMS[:2])
    regs = sidecar.read_metadata(pic)["regions"]
    sidecar.write(pic, {"regions": regs})
    assert "ImageRegion" in _side(pic) and "mwg-rs:Regions" not in _side(pic)
    sidecar.write(pic, {"regions": [_box(class_name="cat")] + regs})
    text = _side(pic)
    assert "ImageRegion" in text and text.count("<mwg-rs:Area") == 1
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["cat", "dog", "Jill"]


def test_boxes_off_appended_region_keeps_the_indices(pic):
    """! @brief An appended region does not jump ahead of the legacy ones: they are written to
    mwg-rs before it and their home, converted losslessly, goes."""
    _write_iptc(pic, _ITEMS[:2])
    regs = sidecar.read_metadata(pic)["regions"]
    sidecar.write(pic, {"regions": regs + [_box(class_name="cat")]})
    text = _side(pic)
    assert "ImageRegion" not in text and text.count("<mwg-rs:Area") == 3
    got = sidecar.read_metadata(pic)["regions"]
    assert [r["class_name"] for r in got] == ["dog", "Jill", "cat"]
    assert got[1]["confirmed"] is False                              # rId "unconfirmed"


def test_boxes_off_edits_of_legacy_regions_stick(pic):
    """! @brief With the boxes module off a renamed, described or deleted legacy region reads
    back as edited: no duplicate, no edit dropped, a deletion that sticks."""
    _write_iptc(pic, _ITEMS[:2])
    regs = sidecar.read_metadata(pic)["regions"]
    regs[0]["class_name"] = "Rex"
    sidecar.write(pic, {"regions": regs})
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["Rex", "Jill"]
    regs = sidecar.read_metadata(pic)["regions"]
    regs[1]["region_description"] = "edited"
    sidecar.write(pic, {"regions": regs})
    got = sidecar.read_metadata(pic)["regions"]
    assert [(r["class_name"], r["region_description"]) for r in got] == [("Rex", ""), ("Jill", "edited")]
    sidecar.write(pic, {"regions": got[:1]})
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["Rex"]
    assert "ImageRegion" not in _side(pic)
    # a deletion from an untouched home
    _write_iptc(pic, _ITEMS[:2])
    sidecar.write(pic, {"regions": sidecar.read_metadata(pic)["regions"][1:]})
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["Jill"]
    assert "ImageRegion" not in _side(pic)


def test_boxes_off_lossy_home_kept_and_edits_stick(pic):
    """! @brief A legacy home with an item mwg-rs can't hold (a circle) is kept verbatim: an
    edited item is written to mwg-rs and hides its original, an item deleted from it shows
    again (documented)."""
    _write_iptc(pic, [_ITEMS[0], _ITEMS[3]])
    regs = sidecar.read_metadata(pic)["regions"]
    assert len(regs) == 2
    regs[0]["class_name"] = "Rex"
    sidecar.write(pic, {"regions": regs})
    assert "ImageRegion" in _side(pic) and _side(pic).count("<mwg-rs:Area") == 1
    got = sidecar.read_metadata(pic)["regions"]
    assert [r["class_name"] for r in got] == ["Rex", "object"]
    sidecar.write(pic, {"regions": got[:1]})
    assert [r["class_name"] for r in sidecar.read_metadata(pic)["regions"]] == ["Rex", "object"]


def test_boxes_off_write_keeps_what_boxes_on_stored(pic):
    """! @brief An mwg-rs region the boxes module wrote over a kept legacy item (same class
    and box, plus tags, description and uuid) is never taken for the legacy item and
    dropped by a write with the module off."""
    _write_iptc(pic, [_ITEMS[0], _ITEMS[3]])
    regs = sidecar.read_metadata(pic)["regions"]
    regs[0].update(region_tags=[{"tag": "smiling", "generated": False}], region_description="note",
                   confirmed=True)
    sidecar.set_legacy_converter(_exact)
    sidecar.write(pic, {"regions": regs})
    sidecar.set_legacy_converter(None)
    got = sidecar.read_metadata(pic)["regions"]
    assert [r["class_name"] for r in got] == ["dog", "object"] and got[0]["region_description"] == "note"
    sidecar.write(pic, {"regions": got + [_box(class_name="cat", cx=.9, cy=.9, w=.05, h=.05)]})
    got = sidecar.read_metadata(pic)["regions"]
    assert [r["class_name"] for r in got] == ["dog", "object", "cat"]
    assert got[0]["region_description"] == "note" and got[0]["region_tags"][0]["tag"] == "smiling"


def test_merge_packet_skips_legacy_regions_once_converted(pic, tmp_path):
    sidecar.set_legacy_converter(_exact)
    _write_iptc(pic, _ITEMS[:3])
    packet = _side(pic)
    sidecar.write(pic, {"regions": sidecar.read_metadata(pic)["regions"]})     # converted
    mwg_sync.merge_packet(pic, packet)                       # a re-index adopts the packet
    assert "ImageRegion" not in _side(pic)
    assert len(sidecar.read_metadata(pic)["regions"]) == 3
    # a sidecar without mwg-rs regions still takes them in
    other = str(tmp_path / "b.jxl")
    open(other, "wb").close()
    sidecar.write(other, {"albums": ["X"]})
    mwg_sync.merge_packet(other, packet)
    assert len(sidecar.read_metadata(other)["regions"]) == 3


_OTHER_PREFIX_PACKET = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:acdRS="http://ns.acdsee.com/regions/1.0/"
  xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
  xmlns:mwg-rs="http://www.metadataworkinggroup.com/schemas/regions/"
  xmlns:stArea="http://ns.adobe.com/xmp/sType/Area#">
<mwg-rs:Regions rdf:parseType="Resource"><mwg-rs:RegionList><rdf:Bag>
 <rdf:li><rdf:Description mwg-rs:Name="Ann" mwg-rs:Type="Face">
  <mwg-rs:Area stArea:x="0.8" stArea:y="0.8" stArea:w="0.1" stArea:h="0.1" stArea:unit="normalized"/>
 </rdf:Description></rdf:li>
</rdf:Bag></mwg-rs:RegionList></mwg-rs:Regions>
<acdRS:Regions rdf:parseType="Resource"><acdRS:RegionList><rdf:Bag>
 <rdf:li rdf:parseType="Resource"><acdRS:Name>Bob</acdRS:Name><acdRS:Type>Face</acdRS:Type>
  <acdRS:DLYArea rdf:parseType="Resource"><acdRS:X>0.5</acdRS:X><acdRS:Y>0.5</acdRS:Y>
   <acdRS:W>0.2</acdRS:W><acdRS:H>0.2</acdRS:H></acdRS:DLYArea></rdf:li>
 <rdf:li rdf:parseType="Resource"><acdRS:Type>Pet</acdRS:Type>
  <acdRS:ALGArea rdf:parseType="Resource"><acdRS:X>0.2</acdRS:X><acdRS:Y>0.3</acdRS:Y>
   <acdRS:W>0.1</acdRS:W><acdRS:H>0.2</acdRS:H></acdRS:ALGArea></rdf:li>
</rdf:Bag></acdRS:RegionList></acdRS:Regions>
<Iptc4xmpExt:DataOnScreen><rdf:Bag><rdf:li rdf:parseType="Resource">
 <Iptc4xmpExt:Region rdf:parseType="Resource"><Iptc4xmpExt:X>0.1</Iptc4xmpExt:X>
  <Iptc4xmpExt:Y>0.6</Iptc4xmpExt:Y><Iptc4xmpExt:W>0.2</Iptc4xmpExt:W><Iptc4xmpExt:H>0.1</Iptc4xmpExt:H>
 </Iptc4xmpExt:Region><Iptc4xmpExt:RegionText>EXIT</Iptc4xmpExt:RegionText>
</rdf:li></rdf:Bag></Iptc4xmpExt:DataOnScreen>
</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>"""


def test_acdsee_and_dataonscreen_under_other_prefixes(pic):
    """! @brief exiv2 names struct fields with the packet's prefix (acdRS:, Iptc4xmpExt:),
    not acdsee-rs: / iptcExt:; both parsers still find the regions, and an mwg-rs
    RegionList item is never taken for an ACDSee one."""
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write(_OTHER_PREFIX_PACKET)
    xmp = xmp_import.resolve_xmp(pic)[0]
    bob, pet = xmp_import.parse_acdsee_regions(xmp)
    assert (bob["class_name"], bob["region_type"], bob["confirmed"]) == ("Bob", "Face", True)
    assert _approx(bob, .5, .5, .2, .2)
    assert (pet["class_name"], pet["confirmed"]) == ("Pet", False) and _approx(pet, .2, .3, .1, .2)
    (dos,) = xmp_import.parse_dataonscreen_regions(xmp)
    assert dos["class_name"] == "EXIT" and dos["region_type"] == "text"
    assert _approx(dos, .2, .65, .2, .1)


def test_acdsee_and_dataonscreen_flattened_and_converted(pic):
    """! @brief ExifTool's flattened DataOnScreen names and the exiv2-prefixed keys read
    the same; a rewrite converts both legacy homes to mwg-rs, nothing lost."""
    sidecar.set_legacy_converter(_exact)
    xmp = {"Xmp.iptcExt.DataOnScreen[1]/iptcExt:RegionX": "0.1",
           "Xmp.iptcExt.DataOnScreen[1]/iptcExt:RegionY": "0.1",
           "Xmp.iptcExt.DataOnScreen[1]/iptcExt:RegionW": "0.2",
           "Xmp.iptcExt.DataOnScreen[1]/iptcExt:RegionH": "0.2",
           "Xmp.acdsee-rs.Regions/acdsee-rs:RegionList[1]/acdsee-rs:Name": "Cy",
           "Xmp.acdsee-rs.Regions/acdsee-rs:RegionList[1]/acdsee-rs:DLYArea/acdsee-rs:X": ".4",
           "Xmp.acdsee-rs.Regions/acdsee-rs:RegionList[1]/acdsee-rs:DLYArea/acdsee-rs:Y": ".4",
           "Xmp.acdsee-rs.Regions/acdsee-rs:RegionList[1]/acdsee-rs:DLYArea/acdsee-rs:W": ".1",
           "Xmp.acdsee-rs.Regions/acdsee-rs:RegionList[1]/acdsee-rs:DLYArea/acdsee-rs:H": ".1"}
    (dos,) = xmp_import.parse_dataonscreen_regions(xmp)
    assert dos["class_name"] == "text" and _approx(dos, .2, .2, .2, .2)
    (cy,) = xmp_import.parse_acdsee_regions(xmp)
    assert cy["class_name"] == "Cy" and _approx(cy, .4, .4, .1, .1)
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write(_OTHER_PREFIX_PACKET)
    before = sidecar.read_metadata(pic)["regions"]
    assert [r["class_name"] for r in before][1:] == ["Bob", "Pet", "EXIT"]
    sidecar.write(pic, {})                                   # left alone
    assert "DLYArea" in _side(pic) and "DataOnScreen" in _side(pic)
    sidecar.write(pic, {"regions": before})                  # converted
    text = _side(pic)
    assert "DataOnScreen" not in text and "acdsee" not in text and "DLYArea" not in text
    after = sidecar.read_metadata(pic)["regions"]
    assert [(r["class_name"], r["confirmed"]) for r in after] == \
        [(r["class_name"], r["confirmed"]) for r in before]


# A well-formed sidecar exiv2 rejects (XMP Toolkit error 203: a duplicate dc:title) that
# holds mwg-rs regions, mm parts and an album.
_REJECTED = ("<?xpacket begin=\"﻿\" id=\"W5M0MpCehiHzreSzNTczkc9d\"?>"
             "<x:xmpmeta xmlns:x=\"adobe:ns:meta/\"><rdf:RDF xmlns:rdf=\"http://www.w3.org/1999/02/22-rdf-syntax-ns#\">"
             "<rdf:Description rdf:about=\"\" xmlns:dc=\"http://purl.org/dc/elements/1.1/\""
             " xmlns:mwg-rs=\"http://www.metadataworkinggroup.com/schemas/regions/\""
             " xmlns:stArea=\"http://ns.adobe.com/xmp/sType/Area#\" xmlns:mm=\"http://mediamanager/ns/1.0/\""
             " xmlns:mwg-coll=\"http://www.metadataworkinggroup.com/schemas/collections/\">"
             "<mwg-rs:Regions rdf:parseType=\"Resource\"><mwg-rs:RegionList><rdf:Bag><rdf:li>"
             "<rdf:Description mwg-rs:Name=\"Ann\" mwg-rs:Type=\"Face\"><mwg-rs:Area stArea:x=\"0.5\""
             " stArea:y=\"0.5\" stArea:w=\"0.2\" stArea:h=\"0.2\" stArea:unit=\"normalized\"/>"
             "</rdf:Description></rdf:li></rdf:Bag></mwg-rs:RegionList></mwg-rs:Regions>"
             f"<mm:analysis>{sidecar.b64_json({'caption': 'kept'})}</mm:analysis>"
             f"<mm:animDelays>{sidecar.b64_json({'delays_ms': [10]})}</mm:animDelays>"
             "<mwg-coll:Collections><rdf:Bag><rdf:li rdf:parseType=\"Resource\"><mwg-coll:CollectionName>Trip"
             "</mwg-coll:CollectionName></rdf:li></rdf:Bag></mwg-coll:Collections>"
             "<dc:title>x</dc:title><dc:title>y</dc:title>"
             "</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>")


def test_unrelated_write_to_a_sidecar_exiv2_rejects_keeps_every_part(pic):
    """! @brief A sidecar that parses as XML but that exiv2 rejects reads as empty; a write of
    another field carries every part it leaves alone verbatim (regions, analysis, animation
    timing, albums) and hands them to the hooks as None (unknown), not as emptied."""
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write(_REJECTED)
    assert sidecar.unreadable(pic) and sidecar.read_metadata(pic)["regions"] == []
    seen = []
    sidecar.register_after_write("t", lambda fp, values: seen.append(values))
    out = sidecar.write(pic, {"flag": {"delete": True}})
    assert out is not None and out["regions"] is None and out["albums"] is None
    assert seen[0]["albums"] is None and seen[0]["flag"] == {"delete": True}
    text = _side(pic)
    for kept in ("Ann", "Trip", sidecar.b64_json({'caption': 'kept'}), "mm:animDelays", "mm:flag"):
        assert kept in text
    assert not sidecar.unreadable(str(os.path.join(os.path.dirname(pic), "none.jxl")))
    with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
        f.write("<x:xmpmeta xmlns:x='adobe:ns:meta/'/>")          # exiv2 rejects it, nothing in it
    assert not sidecar.unreadable(pic)


def test_repair_backs_up_a_sidecar_exiv2_rejects(pic, tmp_path):
    """! @brief repair_sidecar backs up a well-formed sidecar exiv2 rejects (once per
    content) and leaves it as it is; a sidecar exiv2 reads is not copied."""
    side = sidecar.sidecar_path(pic)
    os.makedirs(tmp_path / ".cim")
    with open(side, "w", encoding="utf-8") as f:
        f.write(_REJECTED)
    bak = xmp_export.repair_sidecar(side)
    assert bak and open(bak, encoding="utf-8").read() == _REJECTED
    assert open(side, encoding="utf-8").read() == _REJECTED
    assert xmp_export.repair_sidecar(side) == bak
    ok = str(tmp_path / "ok.jxl")
    sidecar.write(ok, {"regions": [_box()]})
    assert xmp_export.repair_sidecar(sidecar.sidecar_path(ok)) is None


def test_area_namespace_written_right_and_old_one_migrated(pic):
    """! @brief stArea is written as http://ns.adobe.com/xmp/sType/Area# (what other tools
    read); a sidecar written with the URI this app once used still reads, and any rewrite
    (a regions write or another field's) moves it to the right one."""
    sidecar.write(pic, {"regions": [_box()]})
    assert f'xmlns:stArea="{mwg_fields.ST_AREA_URI}"' in _side(pic)
    assert mwg_fields.OLD_ST_AREA_URI not in _side(pic)
    old = _side(pic).replace(mwg_fields.ST_AREA_URI, mwg_fields.OLD_ST_AREA_URI)
    for values in ({"analysis": {"x": 1}}, {"regions": [_box(cx=.4)]}):
        with open(sidecar.sidecar_path(pic), "w", encoding="utf-8") as f:
            f.write(old)
        assert sidecar.read_metadata(pic)["regions"][0]["cx"] == .5
        sidecar.write(pic, values)
        assert mwg_fields.OLD_ST_AREA_URI not in _side(pic)
        assert mwg_fields.ST_AREA_URI in _side(pic)
        assert len(sidecar.read_metadata(pic)["regions"]) == 1
