"""! @file
@brief The app with the albums module off: no album routes, panels (so no album UI in
the web page or the desktop app, which both draw /api/module_ui), feature, tables or
update_file field; the gallery lists as usual (an album= scope matches nothing); and
mwg-coll:Collections in an existing sidecar is carried over verbatim by every sidecar
rewrite, never dropped, and survives a rebuild of a broken sidecar."""
import json
import os
import subprocess
import sys
import textwrap

import pytest

from cimtest import media_path
from modules.metadata import sidecar as SC

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# A sidecar another program wrote: collections with a CollectionURI this app never writes.
COLLECTIONS = ('<mwg-coll:Collections><rdf:Bag><rdf:li rdf:parseType="Resource">'
               '<mwg-coll:CollectionName>Kept Album</mwg-coll:CollectionName>'
               '<mwg-coll:CollectionURI>urn:other:42</mwg-coll:CollectionURI>'
               '</rdf:li></rdf:Bag></mwg-coll:Collections>')


def _foreign_sidecar(path):
    """! @brief Write a sidecar holding mwg-coll:Collections beside `path`."""
    with open(os.path.splitext(path)[0] + ".xmp", "w", encoding="utf-8") as f:
        f.write('<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
                '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                '<rdf:Description rdf:about="" '
                'xmlns:mwg-coll="http://www.metadataworkinggroup.com/schemas/collections/">'
                f'{COLLECTIONS}</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>')


def test_collections_carried_verbatim_without_the_part(app, host, upload):
    """In this app, with the module's sidecar part and hook set aside (the module off):
    a sidecar rewrite keeps mwg-coll as a foreign property, URI and all."""
    rel = upload("off_keep.png", seed=501)
    fp = media_path(rel)
    md = host.get_service("metadata")
    part = md.sidecar.part("albums")
    hook = SC._after_write["albums"]
    md.sidecar.unregister_part("albums")
    md.sidecar.unregister_after_write("albums")
    try:
        _foreign_sidecar(fp)
        assert "albums" not in app.read_metadata(fp)
        assert app.update_file(rel, set={"regions": []}, force=True)["success"]
        with open(os.path.splitext(fp)[0] + ".xmp", encoding="utf-8") as f:
            side = f.read()
        assert "Kept Album" in side and "urn:other:42" in side
        with pytest.raises(ValueError):
            app.update_file(rel, set={"albums": ["X"]})       # no such file field while off
    finally:
        md.sidecar.register_part(part)
        md.sidecar.register_after_write("albums", hook)
    # back on: the module reads it (and owns the property again)
    assert app.read_metadata(fp)["albums"] == ["Kept Album"]


_OFF_SCRIPT = textwrap.dedent('''
    import io, json, os, sys
    sys.path.insert(0, ROOT)
    import manager
    manager.state["auth"]["enabled"] = False
    from cimtest import png_bytes
    h = manager.module_host
    c = manager.app.test_client()
    out = {}
    out["service"] = h.get_service("albums") is not None
    # the albums module's routes and its dependents' (music's own /api/music/albums are not)
    out["routes"] = sorted(r.rule for r in manager.app.url_map.iter_rules()
                           if r.rule.startswith(("/api/album", "/modules/albums/")))
    out["albums_get"] = c.get("/api/albums").status_code
    out["create"] = c.post("/api/albums/create", json={"name": "x"}).status_code
    out["tables"] = sorted(t for t in h.table_kinds() if t in ("albums", "album_members"))
    out["left_tabs"] = [t["id"] for t in h.ui["left_tabs"]]
    # both front ends draw /api/module_ui: no album panel, scope banner, strip or button in it
    ui = c.get("/api/module_ui").get_json()
    out["ui"] = sorted([p["id"] for p in ui["panels"] if p["module_id"] == "albums" or "album" in p["id"]
                        or p["where"]["kind"] == "scope" or p["where"].get("arg") == "album_tools"]
                       + [b["id"] for b in ui["buttons"] if "album" in b["id"] or b["needs"] == "album"])
    out["scope_arg"] = h.scope_arg()
    out["part"] = h.get_service("metadata").sidecar.part("albums") is not None
    r = c.post("/api/upload", data={"file": (io.BytesIO(png_bytes(seed=77)), "off.png"), "mode": "sync",
               "metadata": json.dumps({"albums": ["Nope"]})}, content_type="multipart/form-data")
    rel = r.get_json()["filename"]
    fp = manager.get_safe_path(manager.MEDIA_DIR, rel)
    with open(os.path.splitext(fp)[0] + ".xmp", encoding="utf-8") as f:
        out["upload_sidecar_has_coll"] = "Nope" in f.read()
    with open(os.path.splitext(fp)[0] + ".xmp", "w", encoding="utf-8") as f:
        f.write(SIDECAR)
    out["write"] = manager.update_file(rel, set={"regions": []}, force=True)["success"]
    with open(os.path.splitext(fp)[0] + ".xmp", encoding="utf-8") as f:
        side = f.read()
    out["kept"] = "Kept Album" in side and "urn:other:42" in side
    lst = c.get("/api/list").get_json()
    out["list"] = [lst["success"], rel in [e.get("filename") for e in lst["files"]]]
    full = c.get("/api/list").get_json()["total"]
    lst = c.get("/api/list", query_string={"album": "Kept Album"}).get_json()
    out["list_album"] = [lst["success"], lst["total"] == full]
    # a module asking the core for a scope nobody owns (a saved pipeline scope) gets nothing
    w, p, _t, _s = manager._files_where("", "", "Kept Album")
    out["scoped_rows"] = manager._db().execute("SELECT COUNT(*) FROM files" + w, p).fetchone()[0]
    out["page"] = c.get("/").status_code
    out["metadata_albums"] = "albums" in manager.read_metadata(fp)
    # a sidecar too broken to parse is rebuilt: the membership no module mirrors survives
    with open(os.path.splitext(fp)[0] + ".xmp", "w", encoding="utf-8") as f:
        f.write(SIDECAR.replace("</rdf:Description>", "<broken>"))
    out["rebuild"] = manager._rebuild_sidecar(rel)["success"]
    with open(os.path.splitext(fp)[0] + ".xmp", encoding="utf-8") as f:
        side = f.read()
    out["rebuilt_kept"] = side.count("<mwg-coll:CollectionName>Kept Album<") == 1
    from modules.metadata import mwg_fields, xmp_import
    out["rebuilt_reads"] = mwg_fields.parse_collections(xmp_import.resolve_xmp(fp)[0])
    print("RESULT " + json.dumps(out))
''')


def test_app_with_the_module_off(tmp_path):
    """A fresh app process with the albums module disabled (and the modules that require it
    skipped by the loader)."""
    side = os.path.join(str(tmp_path), "side.xmp")
    _foreign_sidecar(side)
    with open(side, encoding="utf-8") as f:
        sidecar = f.read()
    work = tmp_path / "work"
    work.mkdir()
    (work / "app_config.json").write_text(json.dumps({"modules": {"albums": False}}))
    models = os.path.join(ROOT, "models")
    if os.path.isdir(models):
        os.symlink(models, work / "models", target_is_directory=True)
    script = f"ROOT = {ROOT!r}\nSIDECAR = {sidecar!r}\nsys_path = {os.path.join(ROOT, 'tests')!r}\n" \
             "import sys; sys.path.insert(0, sys_path)\n" + _OFF_SCRIPT
    p = subprocess.run([sys.executable, "-c", script], cwd=str(work), capture_output=True, text=True,
                       timeout=600)
    line = next((x for x in p.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, f"no result (exit {p.returncode}):\n{p.stdout[-3000:]}\n{p.stderr[-3000:]}"
    out = json.loads(line[len("RESULT "):])
    assert out["service"] is False and out["part"] is False
    assert out["routes"] == [], out["routes"]
    assert out["albums_get"] == 404 and out["create"] == 404
    assert out["tables"] == [] and "albums" not in out["left_tabs"]
    assert out["ui"] == [], out["ui"]
    assert out["scope_arg"] is None
    assert out["upload_sidecar_has_coll"] is False       # upload metadata albums: ignored
    assert out["write"] is True and out["kept"] is True   # mwg-coll carried over verbatim
    assert out["list"] == [True, True]
    assert out["list_album"] == [True, True]              # album= means nothing: the plain listing
    assert out["scoped_rows"] == 0                        # an unowned scope value matches nothing
    assert out["page"] == 200
    assert out["metadata_albums"] is False
    # rebuilt with the module off: membership salvaged from the broken sidecar
    assert out["rebuild"] is True and out["rebuilt_kept"] is True
    assert out["rebuilt_reads"] == ["Kept Album"]
