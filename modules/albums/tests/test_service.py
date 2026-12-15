"""! @file
@brief The `albums` service and the module's plumbing: membership through the sidecar
part (one writer: the metadata package), the album_members mirror following the files
(index, rename, delete, sidecar rebuild), the album: search token, upload metadata, the
legacy files.albums migration, and that the core has no album field of its own."""
import glob
import json
import os
import sqlite3

import pytest

from cimtest import media_path
from modules.albums import service as S
from modules.metadata import sidecar as SC


@pytest.fixture
def als(host):
    return host.get_service("albums")


def _sidecar(rel):
    with open(media_path(os.path.splitext(rel)[0] + ".xmp"), encoding="utf-8") as f:
        return f.read()


def test_membership_lives_in_the_sidecar(app, als, upload):
    rel = upload("svc_a.png", seed=401)
    try:
        assert als.add_names(rel, ["SvcOne", " SvcTwo ", "SvcOne"]) is True
        assert als.names(rel) == ["SvcOne", "SvcTwo"]
        side = _sidecar(rel)
        assert "mwg-coll:Collections" in side and "SvcTwo" in side
        assert app.read_metadata(media_path(rel))["albums"] == ["SvcOne", "SvcTwo"]
        assert als.add_names(rel, ["SvcOne"]) is False                 # nothing new
        assert als.remove_names(rel, ["SvcOne"]) is True
        assert als.names(rel) == ["SvcTwo"] and "SvcOne" not in _sidecar(rel)
        assert als.get_many([rel, "nope.jxl"]) == {rel: ["SvcTwo"]}
        assert als.is_member("SvcTwo", rel) and not als.is_member("SvcOne", rel)
        assert als.exists("SvcOne") and "SvcTwo" in als.all_names()   # an emptied album stays
        assert als.get("SvcTwo")["name"] == "SvcTwo" and als.get("nope") is None
        assert als.members("SvcTwo") == [rel]
        assert als.members_map()["SvcTwo"] == {rel}
        # update_file's albums field is the module's sidecar part: set= only, the service merges
        with pytest.raises(ValueError):
            app.update_file(rel, add={"albums": ["X"]})
        # another field's write keeps the albums (None keeps the stored part)
        assert app.update_file(rel, set={"regions": []}, force=True)["success"]
        assert app.read_metadata(media_path(rel))["albums"] == ["SvcTwo"]
    finally:
        for n in ("SvcOne", "SvcTwo"):
            if als.exists(n):
                als.delete(n)


def test_sidecar_exiv2_rejects_keeps_membership(app, als, host, upload):
    """! @brief A sidecar exiv2 rejects (a duplicate dc:title) is no reason to clear a file's
    album_members: another field's write carries its albums verbatim, a re-read leaves
    the mirror alone and a membership change is refused instead of guessing."""
    rel = upload("svc_rejected.png", seed=409)
    try:
        als.add([rel], "SvcRejected")
        side = media_path(os.path.splitext(rel)[0] + ".xmp")
        text = _sidecar(rel).replace("</rdf:Description>", "<dc:title>x</dc:title><dc:title>y</dc:title>"
                                     "</rdf:Description>", 1)
        if "xmlns:dc=" not in text:
            text = text.replace("<rdf:Description ", '<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/" ', 1)
        with open(side, "w", encoding="utf-8") as f:
            f.write(text)
        assert SC.unreadable(media_path(rel))
        assert app.update_file(rel, set={"flag": {"delete": True, "reason": "x"}})["success"]
        assert "SvcRejected" in _sidecar(rel)
        assert als.names(rel) == ["SvcRejected"]
        als.refresh(rel)
        assert als.names(rel) == ["SvcRejected"]
        assert als.file_names(rel) is None and als.add_names(rel, ["Other"]) is False
        assert "SvcRejected" in _sidecar(rel)
    finally:
        for n in ("SvcRejected", "Other"):
            if als.exists(n):
                als.delete(n)
        for bak in glob.glob(media_path(".cim/xmp-backup/svc_rejected*")):
            os.remove(bak)


def test_mirror_follows_the_files(app, als, host, upload):
    rel = upload("svc_b.png", seed=402)
    try:
        als.add([rel], "SvcMirror")
        db = host.db()
        db.execute("UPDATE album_members SET added=5 WHERE rel_path=?", (rel,))
        als.set_position(rel, "SvcMirror", 3)
        db.commit()
        # a re-index reads the sidecar again and keeps when it joined and its position
        assert app._index_file(rel, force=True) is not False
        row = db.execute("SELECT added, position FROM album_members WHERE rel_path=?", (rel,)).fetchone()
        assert (row["added"], row["position"]) == (5, 3)
        # a lost mirror row comes back from the file
        db.execute("DELETE FROM album_members WHERE rel_path=?", (rel,))
        db.commit()
        als.refresh(rel)
        assert als.names(rel) == ["SvcMirror"]
        als.restore([rel])                       # the position comes back from its cim:Data
        assert db.execute("SELECT position FROM album_members WHERE rel_path=?", (rel,)).fetchone()[0] == 3
        # a broken sidecar rebuilt: the membership and its position are written back
        res = app._rebuild_sidecar(rel)
        assert res["success"], res
        assert als.names(rel) == ["SvcMirror"] and "SvcMirror" in _sidecar(rel)
        assert db.execute("SELECT position FROM album_members WHERE rel_path=?", (rel,)).fetchone()[0] == 3
        # a move repoints the rows
        moved = "svcmoved/" + os.path.basename(rel)
        ok, err = app._move_file(rel, moved)
        assert ok, err
        upload.made.append(moved)
        assert als.members("SvcMirror") == [moved] and als.names(rel) == []
        rel = moved
    finally:
        als.delete("SvcMirror")
    # a deleted file's rows go
    als.add([rel], "SvcGone")
    try:
        app._purge_file_everywhere(rel)
        assert als.names(rel) == []
    finally:
        als.delete("SvcGone")


def test_membership_changes_start_from_the_file_not_a_stale_mirror(app, als, host, upload):
    """! @brief While the module was off the file gained
    memberships the mirror never saw. Adding, removing and renaming start from what the
    sidecar holds, so nothing it held is written away; the startup pass (stale()) finds
    the files indexed since its mark and the rows whose file left the library."""
    rel = upload("svc_stale.png", seed=407)
    db = host.db()
    try:
        als.add([rel], "SvcHeld")
        als.add_names(rel, ["SvcHeld2"])
        db.execute("DELETE FROM album_members WHERE rel_path=?", (rel,))   # the stale mirror
        db.commit()
        assert als.names(rel) == []
        assert als.add([rel], "SvcNew") == 1
        assert app.read_metadata(media_path(rel))["albums"] == ["SvcHeld", "SvcHeld2", "SvcNew"]
        assert als.names(rel) == ["SvcHeld", "SvcHeld2", "SvcNew"]
        db.execute("DELETE FROM album_members WHERE rel_path=?", (rel,))
        db.commit()
        assert als.remove([rel], "SvcNew") == 1
        assert app.read_metadata(media_path(rel))["albums"] == ["SvcHeld", "SvcHeld2"]
        # adding what the file already holds writes nothing, but mends the mirror
        db.execute("DELETE FROM album_members WHERE rel_path=?", (rel,))
        db.commit()
        assert als.add_names(rel, ["SvcHeld"]) is False and als.names(rel) == ["SvcHeld", "SvcHeld2"]
        assert als.rename("SvcHeld2", "SvcRenamed") == 1
        assert app.read_metadata(media_path(rel))["albums"] == ["SvcHeld", "SvcRenamed"]
        # the startup pass: files indexed after the mark, rows whose file is gone
        rowid = db.execute("SELECT rowid FROM files WHERE rel_path=?", (rel,)).fetchone()[0]
        top, rels = als.stale(rowid - 1)
        assert top >= rowid and rels[0] == rel
        db.execute("INSERT OR IGNORE INTO album_members(album, rel_path, added) VALUES (?,?,?)",
                   ("SvcHeld", "svc_gone/x.png", 1))
        db.commit()
        top, rels = als.stale(top)
        assert rels == ["svc_gone/x.png"]
        als.rebuild(rels)
        assert als.names("svc_gone/x.png") == [] and als.stale(top) == (top, [])
    finally:
        for n in ("SvcHeld", "SvcHeld2", "SvcNew", "SvcRenamed"):
            if als.exists(n):
                als.delete(n)


def test_album_created_event_fires_once_after_commit(app, als, host, upload):
    """! @brief The mirror's after-write hook runs inside the core's
    DB transaction, which a busy database retries; the album it creates is announced once,
    after the commit, not once per attempt."""
    rel = upload("svc_event.png", seed=408)
    seen = []

    class Policy:
        def album_event(self, event, **kw):
            seen.append((event, kw.get("name")))
    pol = Policy()
    host.access_policies.append(pol)
    try:
        def retried(filepath, values, after):
            after()
            host.db().rollback()
            after()
            host.db().commit()
        out = SC.write(media_path(rel), {"albums": ["SvcEvent"]}, mirror=retried)
        assert out is not None and seen == []          # nothing announced inside the transaction
        als.flush_created()
        assert seen == [("created", "SvcEvent")]
        als.flush_created()
        assert seen == [("created", "SvcEvent")]
        # through update_file: once
        assert als.add_names(rel, ["SvcEvent2"])
        assert [e for e in seen if e[1] == "SvcEvent2"] == [("created", "SvcEvent2")]
    finally:
        host.access_policies.remove(pol)
        for n in ("SvcEvent", "SvcEvent2"):
            if als.exists(n):
                als.delete(n)


def test_an_xmp_patch_of_collections_reaches_the_mirror(app, als, host, upload):
    """mwg-coll changed as a plain XMP property (the XMP editor deleting it) rather than
    through the albums part: file.metadata_changed brings the mirror in step, like the
    tagging and rating mirrors; a write that does not touch mwg-coll leaves it alone."""
    rel = upload("svc_patch.png", seed=405)
    try:
        als.add([rel], "SvcPatch")
        assert host.update_file(rel, xmp={"dc.title": "t"})["success"]
        assert als.names(rel) == ["SvcPatch"]
        res = host.update_file(rel, xmp={"Xmp.mwg-coll.Collections": None})
        assert res["success"], res
        assert "SvcPatch" not in _sidecar(rel) and als.names(rel) == []
        assert S.touches(["xmp:Xmp.mwg-coll.Collections"]) and not S.touches(["xmp:dc.title", "exif:Rating"])
    finally:
        als.delete("SvcPatch")


def test_search_token_and_listing_scope(client, als, upload):
    a, b = upload("svc_c.png", seed=403), upload("svc_d.png", seed=404)
    try:
        als.add([a], "Svc Token")
        got = client.get("/api/list", query_string={"q": 'album:"Svc Token"'}).get_json()
        assert [f["filename"] for f in got["files"] if f.get("filename") in (a, b)] == [a]
        got = client.get("/api/list", query_string={"q": '-album:"Svc Token"'}).get_json()
        names = {f.get("filename") for f in got["files"]}
        assert a not in names
        assert client.get("/api/list_all", query_string={"album": "Svc Token"}).get_json()["filenames"] == [a]
    finally:
        als.delete("Svc Token")


def test_upload_metadata_albums(app, als, upload):
    rel = upload("svc_e.png", seed=405, metadata=json.dumps({"albums": ["SvcUpload", ""]}))
    try:
        assert als.names(rel) == ["SvcUpload"]
        # the same bytes again: merged into the existing file
        j = upload("svc_e_again.png", seed=405, raw=True, metadata=json.dumps({"albums": ["SvcUpload2"]}))
        assert j["duplicate"] and j["filename"] == rel
        assert als.names(rel) == ["SvcUpload", "SvcUpload2"]
    finally:
        for n in ("SvcUpload", "SvcUpload2"):
            if als.exists(n):
                als.delete(n)


def test_sync_push_and_pull(app, als, host, upload):
    rel = upload("svc_f.png", seed=406)
    try:
        als.create("SvcPush", "kept in the DB")
        als.add([rel], "SvcPush")
        # the mirror into the cover file was lost: a push writes it again
        host.core.set_file_data(rel, "album", None)
        host.emit("library.sync", direction="push", rel_paths=None)
        assert host.core.file_data(rel, "album")["description"] == "kept in the DB"
        # a pull rebuilds the membership from the file
        host.db().execute("DELETE FROM album_members WHERE rel_path=?", (rel,))
        host.db().commit()
        host.emit("library.sync", direction="pull", rel_paths=[rel])
        assert als.names(rel) == ["SvcPush"]
    finally:
        als.delete("SvcPush")


def test_tables_and_feature_belong_to_the_module(app, host):
    kinds = host.table_kinds()
    assert kinds["albums"] == {"kind": "state", "module_id": "albums"}
    assert kinds["album_members"] == {"kind": "mirrored", "module_id": "albums"}
    import features
    assert features.FEATURE_OWNERS.get("tab.albums") == "albums"
    assert "albums" not in app.FILE_FIELDS
    assert host.scope_arg() == "album"


def test_policies_answer_through_the_service(als, host):
    class Strict:
        def album_level(self, name):
            return "read" if name == "SvcRO" else None

        def albums_clause(self, alias):
            return [f"{alias}.name='SvcRO'"], []

        def album_info(self, name):
            return {"owner": "ann"}

    calls = []

    class Listener:
        def album_event(self, event, **kw):
            calls.append((event, kw.get("name") or kw.get("new")))

    als.create("SvcRO")
    als.create("SvcHidden")
    host.access_policies.extend([Strict(), Listener()])
    try:
        assert als.level("SvcRO") == "read" and not als.can_edit("SvcRO")
        assert als.level("SvcHidden") is None
        assert [a["name"] for a in als.list() if a["name"].startswith("Svc")] == ["SvcRO"]
        assert als.info("SvcRO")["owner"] == "ann"          # the later policy's answer wins
        als.rename("SvcHidden", "SvcHidden2")
        assert ("renamed", "SvcHidden2") in calls
    finally:
        del host.access_policies[-2:]
        als.delete("SvcRO")
        als.delete("SvcHidden2")
    als.register_enricher(lambda names: {n: "note" for n in names if n == "SvcNote"})
    try:
        assert als.enrich([{"name": "SvcNote"}, {"name": "x"}]) == [{"name": "SvcNote", "notes": ["note"]},
                                                                  {"name": "x"}]
    finally:
        als.enrichers.pop()


def test_sort_tokens(als):
    assert als.sort_clean("") == "" and als.sort_clean("-Added") == "-added"
    assert als.sort_clean("manual") == "manual"
    with pytest.raises(ValueError):
        als.sort_clean("bogus")
    with pytest.raises(ValueError):
        als.sort_clean("a b")
    assert als.order("x", "added")[0].endswith("ASC") and als.order("x", "")[0] == ""


def test_migrate_legacy_core_tables(tmp_path):
    """A library from before the module: the core's albums tables (no sort / position) and
    the files.albums cache. The cache is folded in where a file has no rows, then blanked;
    the column stays. A second run changes nothing."""
    db = sqlite3.connect(str(tmp_path / "lib.db"))
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE files (rel_path TEXT PRIMARY KEY, albums TEXT DEFAULT '[]');
        CREATE TABLE albums (name TEXT PRIMARY KEY, description TEXT DEFAULT '', cover TEXT DEFAULT '', created REAL);
        CREATE TABLE album_members (album TEXT NOT NULL, rel_path TEXT NOT NULL, added REAL,
                                    PRIMARY KEY (album, rel_path));
        INSERT INTO files VALUES ('a.jxl', '["Old", "Both"]'), ('b.jxl', '["Cached"]'), ('c.jxl', '[]');
        INSERT INTO albums(name, description, created) VALUES ('Both', 'kept', 1);
        INSERT INTO album_members VALUES ('Both', 'a.jxl', 7);
    """)
    db.executescript(S.ALBUMS_DDL + S.MEMBERS_DDL)

    class Log:
        def info(self, msg):
            pass
    assert S.migrate(db, Log()) == 1                       # b.jxl only: a.jxl had rows
    cols = {r[1] for r in db.execute("PRAGMA table_info(albums)")}
    assert {"sort", "cover", "description", "created"} <= cols
    assert "position" in {r[1] for r in db.execute("PRAGMA table_info(album_members)")}
    rows = {(r["album"], r["rel_path"]) for r in db.execute("SELECT album, rel_path FROM album_members")}
    assert rows == {("Both", "a.jxl"), ("Cached", "b.jxl")}
    assert db.execute("SELECT description FROM albums WHERE name='Both'").fetchone()[0] == "kept"
    assert {r[0] for r in db.execute("SELECT albums FROM files")} == {"[]"}
    assert "albums" in {r[1] for r in db.execute("PRAGMA table_info(files)")}
    assert S.migrate(db, Log()) == 0
    db.close()
