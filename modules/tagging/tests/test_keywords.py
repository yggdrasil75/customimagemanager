"""! @file
@brief The tagging module's keyword stores: the mwg-kw tree built and parsed (nested
nodes, Applied flags, "/" kept inside a segment), written as XMP properties through the
metadata service (replaced whole, the sidecar created when missing), dc:subject and the
Lightroom / digiKam paths, and None leaving a part untouched."""
import os

import pytest
from PIL import Image

from modules.tagging import keywords as kwmod

pyexiv2 = pytest.importorskip("pyexiv2")


def _tree(*paths, applied=True):
    return [{"path": list(p), "applied": applied} for p in paths]


def test_build_then_parse_roundtrip():
    tree = (_tree(["general", "1girl"], ["general", "AC/DC"], ["location", "usa", "nc"])
            + [{"path": ["general", "maybe"], "applied": False},
               {"path": ["location", "usa"], "applied": True}])
    patch = kwmod.build_patch(tree)
    # arrays are declared before their items
    keys = list(patch)
    assert keys[0] == kwmod._HIER and patch[keys[0]] == 'type="Bag"'
    raw = {k: v for k, v in patch.items() if v != 'type="Bag"'}
    raw[kwmod.KW_ROOT] = 'type="Struct"'
    got, has_tree = kwmod.parse_tree(raw)
    assert has_tree
    as_set = {(tuple(e["path"]), e["applied"]) for e in got}
    assert (("general", "1girl"), True) in as_set
    assert (("general", "AC/DC"), True) in as_set          # "/" stays inside the segment
    assert (("general", "maybe"), False) in as_set         # an un-applied leaf
    assert (("location", "usa"), True) in as_set           # an applied interior node
    assert (("location", "usa", "nc"), True) in as_set
    assert not any(e["path"] == ["general"] for e in got)  # un-applied interior: not listed


def test_parse_ignores_absent_tree():
    got, has_tree = kwmod.parse_tree({"Xmp.dc.subject": ["a"]})
    assert got == [] and has_tree is False


def test_flat_and_hierarchies():
    raw = {"Xmp.dc.subject": ["Cat", "dog"], "Xmp.acdsee.Keywords": ["cat", "bird"],
           "Xmp.lr.hierarchicalSubject": ["Music|AC/DC", "places|usa"],
           "Xmp.digiKam.TagsList": ["places/usa", "a/b"]}
    assert kwmod.flat_from_xmp(raw) == ["Cat", "dog", "bird"]
    assert kwmod.hierarchies_from_xmp(raw) == [["Music", "AC/DC"], ["places", "usa"], ["a", "b"]]


@pytest.fixture
def jpeg(app):
    made = []

    def make(name):
        p = os.path.join(app.MEDIA_DIR, name)
        Image.new("RGB", (16, 12), (200, 10, 10)).save(p, "JPEG")
        made.append(name)
        return name, p
    yield make
    for name in made:
        app._purge_file_everywhere(name)
        for ext in (".jpg", ".xmp"):
            try:
                os.remove(os.path.join(app.MEDIA_DIR, os.path.splitext(name)[0] + ext))
            except OSError:
                pass


def _kw(host):
    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    return tg.kw


def test_write_read_replace(host, jpeg):
    name, fp = jpeg("kw_a.jpg")
    kw = _kw(host)
    first = kw.read(name)
    assert first["tree"] == [] and first["has_tree"] is False
    res = kw.write(name, tree=_tree(["general", "cat"], ["location", "usa", "nc"]),
                   keywords=["cat", "nc"], hierarchies=[["places", "usa"]])
    assert res["success"], res
    assert os.path.isfile(os.path.splitext(fp)[0] + ".xmp")
    got = kw.read(name)
    assert got["has_tree"]
    assert [e["path"] for e in got["tree"]] == [["general", "cat"], ["location", "usa", "nc"]]
    assert got["keywords"][:2] == ["cat", "nc"]
    assert got["hierarchies"] == [["places", "usa"]]
    # a smaller tree replaces the old one whole; None leaves keywords and paths
    res = kw.write(name, tree=_tree(["general", "dog"]))
    assert res["success"], res
    got = kw.read(name)
    assert [e["path"] for e in got["tree"]] == [["general", "dog"]]
    assert "cat" in got["keywords"] and got["hierarchies"] == [["places", "usa"]]
    # [] removes the tree, the keywords and the paths
    res = kw.write(name, tree=[], keywords=[], hierarchies=[])
    assert res["success"], res
    got = kw.read(name)
    assert got["tree"] == [] and got["has_tree"] is False
    assert got["keywords"] == [] and got["hierarchies"] == []


def test_tree_survives_a_core_sidecar_rewrite(host, jpeg):
    name, _fp = jpeg("kw_b.jpg")
    kw = _kw(host)
    # nodes with children are written by exiv2 as nested rdf:Description structs
    tree = _tree(["general", "kept"], ["location", "usa", "nc"])
    assert kw.write(name, tree=tree, keywords=["kept", "nc"])["success"]
    # description edits rewrite the whole sidecar: the tree and dc:subject are carried
    # whole, again and again (a nested struct is never flattened into top-level props)
    for i in range(3):
        assert host.update_file(name, set={"description": f"hello {i}"})["success"]
        got = kw.read(name)
        assert [e["path"] for e in got["tree"]] == [["general", "kept"], ["location", "usa", "nc"]]
        assert got["keywords"][:2] == ["kept", "nc"]


def test_a_file_without_a_sidecar_reads_its_legacy_keywords(host, jpeg):
    """No sidecar yet (not indexed): the metadata module answers with what the file's
    own blocks say (IPTC Keywords, XPKeywords)."""
    name, fp = jpeg("kw_c.jpg")
    with pyexiv2.Image(fp) as img:
        img.modify_iptc({"Iptc.Application2.Keywords": ["harbour", "boat"]})
        img.modify_exif({"Exif.Image.XPKeywords": "sea"})
    assert _kw(host).read(name)["keywords"] == ["harbour", "boat", "sea"]


def test_flat_lists_are_written_as_bags(host, jpeg):
    """dc:subject and lr:hierarchicalSubject are XMP Bags (MWG); exiv2 would write a
    plain list as an rdf:Seq. Rewriting replaces the bag whole, shorter lists included."""
    name, fp = jpeg("kw_bag.jpg")
    kw = _kw(host)
    side = os.path.splitext(fp)[0] + ".xmp"
    assert kw.write(name, keywords=["a", "b", "c"], hierarchies=[["x", "y"]])["success"]
    assert kw.write(name, keywords=["b", "a"])["success"]
    text = open(side, encoding="utf-8").read()
    subj = text[text.index("<dc:subject"):text.index("</dc:subject>")]
    assert "<rdf:Bag>" in subj and "<rdf:Seq>" not in subj
    lr = text[text.index("<lr:hierarchicalSubject"):text.index("</lr:hierarchicalSubject>")]
    assert "<rdf:Bag>" in lr and "x|y" in lr
    got = kw.read(name)
    assert got["keywords"] == ["b", "a"] and got["hierarchies"] == [["x", "y"]]
