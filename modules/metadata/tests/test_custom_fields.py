"""! @file
@brief Custom metadata fields: PNG text chunks written without touching anything
else, module-declared XMP namespaces / EXIF tags / IPTC datasets written through
update_file, declared multi-home fields, the filtered read, and the HTTP API's
per-key permissions."""
import io
import os
import struct
import zlib

import pytest
from PIL import Image

from cimtest import signed_in_as

pyexiv2 = pytest.importorskip("pyexiv2")


def _png(path, text=None):
    img = Image.new("RGB", (16, 12), (10, 120, 200))
    from PIL import PngImagePlugin
    info = PngImagePlugin.PngInfo()
    for k, v in (text or {}).items():
        info.add_text(k, v)
    img.save(path, "PNG", pnginfo=info)
    return path


def _chunk_types(path):
    with open(path, "rb") as fh:
        data = fh.read()
    pos, out = 8, []
    while pos < len(data):
        n, t = struct.unpack(">I4s", data[pos:pos + 8])
        out.append((t, data[pos + 8:pos + 8 + n]))
        pos += 12 + n
    return out


@pytest.fixture
def media(app):
    made = []

    def make(name, kind="png", **kw):
        p = os.path.join(app.MEDIA_DIR, name)
        if kind == "png":
            _png(p, **kw)
        else:
            Image.new("RGB", (16, 12), (200, 10, 10)).save(p, "JPEG")
        made.append(name)
        return name, p
    yield make
    for name in made:
        app._purge_file_everywhere(name)
        for ext in (os.path.splitext(name)[1], ".xmp"):
            try:
                os.remove(os.path.join(app.MEDIA_DIR, os.path.splitext(name)[0] + ext))
            except OSError:
                pass


@pytest.fixture
def svc(host):
    s = host.get_service("metadata")
    assert s is not None and hasattr(s, "declare_field")
    return s


@pytest.fixture(autouse=True)
def _undeclare(app, host):
    """! What a test declares (EXIF tags, XMP namespaces, fields, IPTC datasets,
    containers) is process-wide: take it back out so later tests (stacks, the index)
    see the stock schema - a declared indexed field would be read for every file
    indexed afterwards."""
    from modules.metadata import exif_fields, exiv2_keys, xmp_export, xmp_fields
    reg = host.get_service("metadata").registry
    groups = {g.name: {f.tag_id for f in g.fields} for g in exif_fields.EXIF_GROUPS}
    namespaces = list(xmp_fields.XMP_NAMESPACES)
    by_token = dict(xmp_fields.NS_BY_TOKEN)
    ns_fields = {id(ns): list(ns.fields) for ns in namespaces}
    open_ns = set(xmp_fields.OPEN_NAMESPACES)
    fields, iptc, containers = dict(reg.fields), set(reg.iptc_writable), dict(reg.containers)
    writers = dict(app._container_writers)
    yield
    for g in exif_fields.EXIF_GROUPS:
        for f in list(g.fields):
            if f.tag_id not in groups.get(g.name, ()):
                exif_fields.undeclare_tag(g.name, f.tag_id)
                exiv2_keys.forget_tag(g.name, f.tag_id)
    for ns in namespaces:
        ns.fields[:] = ns_fields[id(ns)]
    xmp_fields.XMP_NAMESPACES[:] = namespaces
    xmp_fields.NS_BY_TOKEN.clear()
    xmp_fields.NS_BY_TOKEN.update(by_token)
    xmp_fields.OPEN_NAMESPACES.clear()
    xmp_fields.OPEN_NAMESPACES.update(open_ns)
    xmp_export._SCHEMA = None
    reg.fields.clear()
    reg.fields.update(fields)
    reg.iptc_writable.clear()
    reg.iptc_writable.update(iptc)
    reg.containers.clear()
    reg.containers.update(containers)
    app._container_writers.clear()
    app._container_writers.update(writers)


# -- PNG text chunks --------------------------------------------------------------------
def test_png_text_round_trip_keeps_every_other_chunk(tmp_path):
    from modules.metadata import png_text
    p = _png(str(tmp_path / "a.png"), text={"parameters": "steps: 20", "keep": "me"})
    before = [c for c in _chunk_types(p) if c[0] not in (b"tEXt", b"zTXt", b"iTXt")]
    res = png_text.write_text(p, {"chara": "eyJhIjoxfQ==", "parameters": None, "note": "café ☃"})
    assert res["success"], res
    assert res["written"] == ["chara", "note"] and res["deleted"] == ["parameters"]
    after = [c for c in _chunk_types(p) if c[0] not in (b"tEXt", b"zTXt", b"iTXt")]
    assert after == before  # IHDR / IDAT / IEND byte-identical, same order
    got = png_text.read_text(p)
    assert got == {"keep": "me", "chara": "eyJhIjoxfQ==", "note": "café ☃"}
    Image.open(p).load()  # still decodes
    # text chunks sit before the image data
    types = [t for t, _ in _chunk_types(p)]
    assert max(i for i, t in enumerate(types) if t in (b"tEXt", b"iTXt")) < types.index(b"IDAT")


def test_png_write_refuses_a_damaged_file_and_leaves_it(tmp_path):
    from modules.metadata import png_text
    p = _png(str(tmp_path / "bad.png"))
    data = bytearray(open(p, "rb").read())
    data[-20] ^= 0xFF  # flip a byte inside the last IDAT: its CRC no longer matches
    open(p, "wb").write(bytes(data))
    res = png_text.write_text(p, {"chara": "x"})
    assert not res["success"] and "damaged" in res["error"]
    assert open(p, "rb").read() == bytes(data)
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".tmp")]


def test_png_invalid_keyword_is_skipped(tmp_path):
    from modules.metadata import png_text
    p = _png(str(tmp_path / "k.png"))
    res = png_text.write_text(p, {" bad": "x", "ok": "y", "b" * 80: "z"})
    assert res["success"] and res["written"] == ["ok"]
    assert {s["key"] for s in res["skipped"]} == {" bad", "b" * 80}


# -- container keys through the service -------------------------------------------------
def test_filtered_read_returns_exactly_what_was_asked(svc, media):
    rel, _p = media("cf_read.png", text={"parameters": "steps: 20", "other": "x"})
    vals = svc.read(rel, ["png:parameters", "png:missing", "xmp:dc:title"])
    assert vals == {"png:parameters": "steps: 20", "png:missing": None, "xmp:dc:title": None}
    every = svc.read(rel, ["png:*"])
    assert every == {"png:parameters": "steps: 20", "png:other": "x"}


def test_png_write_goes_through_update_file(app, host, svc, media):
    rel, p = media("cf_png.png")
    seen = []
    host.on("file.metadata_changed", lambda rel_path, abs_path=None, fields=(): seen.append((rel_path, list(fields))))
    try:
        out = svc.write(rel, {"png:parameters": "steps: 30"})
        assert out["success"], out
        assert "png:parameters" in out["changed"]
        assert any(r == rel and "png:parameters" in f for r, f in seen)
        assert svc.read(rel, ["png:parameters"])["png:parameters"] == "steps: 30"
        # the search index followed the write
        rows = app._db().execute("SELECT ns, tag, value FROM metadata_index WHERE rel_path=? AND ns='png'",
                                 (rel,)).fetchall()
        assert [tuple(r) for r in rows] == [("png", "parameters", "steps: 30")]
    finally:
        host.event_hooks["file.metadata_changed"].pop()


def test_png_key_on_a_jpeg_is_skipped_not_written(svc, media):
    rel, p = media("cf_skip.jpg", kind="jpeg")
    raw = open(p, "rb").read()
    out = svc.write(rel, {"png:chara": "x"})
    assert not out["success"] and out["skipped"][0]["key"] == "png:chara"
    assert open(p, "rb").read() == raw


def test_update_file_rejects_an_unknown_container(app, media):
    rel, _p = media("cf_unknown.png")
    with pytest.raises(ValueError):
        app.update_file(rel, patch={"nope": {"a": 1}})
    with pytest.raises(ValueError):
        app.update_file(rel, patch={"png": {"a": "1"}}, dont_write=True)


def test_declared_xmp_namespace_is_writable_struct_paths_included(svc, media):
    svc.declare_xmp_namespace("cimtestns", "https://example.invalid/ns/cimtest/1.0/",
                              fields=[{"name": "Score"}], open=True)
    rel, _p = media("cf_xmp.jpg", kind="jpeg")
    out = svc.write(rel, {"xmp:cimtestns:Score": "7",
                          "xmp:cimtestns:Info/cimtestns:Kind": "demo"})
    assert out["success"], out
    vals = svc.read(rel, ["xmp:cimtestns:Score", "xmp:cimtestns:Info/cimtestns:Kind"])
    assert vals == {"xmp:cimtestns:Score": "7", "xmp:cimtestns:Info/cimtestns:Kind": "demo"}
    # an undeclared namespace is readable but not writable
    out = svc.write(rel, {"xmp:undeclaredns:Thing": "x"})
    assert not out["success"] and "declare" in out["skipped"][0]["reason"]


def test_custom_xmp_survives_a_core_sidecar_rewrite(app, svc, media):
    svc.declare_xmp_namespace("cimtestns", "https://example.invalid/ns/cimtest/1.0/", open=True)
    rel, _p = media("cf_keep.jpg", kind="jpeg")
    assert svc.write(rel, {"xmp:cimtestns:Score": "9"})["success"]
    assert app.update_file(rel, add={"tags": ["kept"]})["success"]  # rebuilds the sidecar
    assert svc.read(rel, ["xmp:cimtestns:Score"])["xmp:cimtestns:Score"] == "9"


def test_declared_exif_tag(svc, media):
    svc.declare_exif_tag("Image", 0xC7A0, "CimTestTag", "string", note="test tag")
    rel, p = media("cf_exif.jpg", kind="jpeg")
    out = svc.write(rel, {"exif:CimTestTag": "hello"})
    assert out["success"], out
    assert svc.read(rel, ["exif:CimTestTag"]) == {"exif:CimTestTag": "hello"}


def test_iptc_write_needs_a_declaration(svc, media):
    rel, p = media("cf_iptc.jpg", kind="jpeg")
    out = svc.write(rel, {"iptc:Headline": "hd"})
    assert not out["success"]
    svc.declare_iptc_dataset("Headline")
    out = svc.write(rel, {"iptc:Headline": "hd"})
    assert out["success"], out
    assert svc.read(rel, ["iptc:Headline"]) == {"iptc:Headline": "hd"}
    Image.open(p).load()


# -- declared fields --------------------------------------------------------------------
def test_declared_field_writes_every_home_the_file_can_hold(svc, media):
    svc.declare_xmp_namespace("cimtestns", "https://example.invalid/ns/cimtest/1.0/", open=True)
    svc.declare_field("cimtest_card", ["png:cimtestcard", "xmp:cimtestns:Card"],
                      codec="base64json", module_id="metadata", index=lambda v: {"name": v.get("name")})
    card = {"name": "Ada", "tags": ["x"]}
    png_rel, png_p = media("cf_field.png")
    jpg_rel, jpg_p = media("cf_field.jpg", kind="jpeg")
    assert svc.write(png_rel, {"cimtest_card": card})["success"]
    out = svc.write(jpg_rel, {"cimtest_card": card})
    assert out["success"] and not out["skipped"], out  # the JPEG has no PNG home: XMP only
    assert svc.read(png_rel, ["cimtest_card"]) == {"cimtest_card": card}
    assert svc.read(jpg_rel, ["cimtest_card"]) == {"cimtest_card": card}
    assert "png:cimtestcard" in svc.read(png_rel, ["png:*"])
    # delete clears every home
    assert svc.write(png_rel, {"cimtest_card": None})["success"]
    assert svc.read(png_rel, ["cimtest_card", "png:cimtestcard"]) == {"cimtest_card": None,
                                                                      "png:cimtestcard": None}


def test_declared_field_is_owned_by_its_module(svc):
    svc.declare_field("cimtest_owned", ["png:owned"], module_id="mod_a")
    with pytest.raises(ValueError):
        svc.declare_field("cimtest_owned", ["png:owned"], module_id="mod_b")
    with pytest.raises(ValueError):
        svc.declare_field("cimtest_bad", ["nocontainer:x"], module_id="mod_a")


# -- HTTP API ---------------------------------------------------------------------------
def test_http_read_write_check_each_key(app, client, media):
    rel, _p = media("cf_http.png", text={"parameters": "p"})
    r = client.post("/api/metadata/fields/read", json={"filename": rel, "fields": ["png:parameters"]})
    assert r.get_json()["values"] == {"png:parameters": "p"}
    viewer = {"id": 99, "username": "cfviewer", "is_admin": False, "role": "viewer",
              "features": {"meta.png": 1, "meta.xmp": 0}}
    with signed_in_as(app, viewer):
        j = client.post("/api/metadata/fields/read",
                        json={"filename": rel, "fields": ["png:parameters", "xmp:dc:title"]}).get_json()
        assert j["values"] == {"png:parameters": "p"} and j["denied"] == ["xmp:dc:title"]
        r = client.post("/api/metadata/fields/write", json={"filename": rel, "values": {"png:parameters": "q"}})
        assert r.status_code == 403
    r = client.post("/api/metadata/fields/write", json={"filename": rel, "values": {"png:parameters": "q"}})
    assert r.status_code == 200 and r.get_json()["success"]
    cat = client.get("/api/metadata/fields").get_json()
    assert {"xmp", "exif", "iptc", "png"} <= {c["name"] for c in cat["containers"]}


def test_zz_declarations_do_not_outlive_their_test(svc):
    """! (Runs after the tests above.) Their EXIF tag, namespace and fields are gone, so
    the rest of the suite indexes and writes with the stock schema."""
    from modules.metadata import exif_fields, exiv2_keys, xmp_fields
    assert exif_fields.field_lookup("Image", "CimTestTag") is None
    assert "cimtestns" not in xmp_fields.NS_BY_TOKEN and "cimtestns" not in xmp_fields.OPEN_NAMESPACES
    assert not any(n.startswith("cimtest") for n in svc.registry.fields)
    assert "Iptc.Application2.Headline" not in svc.registry.iptc_writable
    raw = exif_fields.field_lookup("Image", "OriginalRawFileName")
    assert exiv2_keys.exiv2_key("Image", raw).startswith("Exif.Image.")
