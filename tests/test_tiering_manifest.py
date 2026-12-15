"""! @file
@brief Lost tier objects are recoverable whatever their kind: each tier's manifest
(on the tier's own disk) records object -> rel_path, so a file with no sidecar
DocumentID (a song, a .cue, a file whose sidecar could not be written) is relinked
too; failing that, a `files` row with the same sha256 finds its home. Nothing an
object is not deleted on purpose (a tombstone) is ever removed by gc - a link in the
trash bin keeps its object - and edits rewrite the object in place instead of
replacing the link with a real file in media/."""
import hashlib
import os
import sqlite3
import time

import pytest

import tiering


@pytest.fixture
def lib(tmp_path):
    media, tier = tmp_path / "media", tmp_path / "nvme"
    media.mkdir()
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute("CREATE TABLE files (rel_path TEXT PRIMARY KEY, sha256 TEXT)")
    keys = ("cfg", "media_dir", "db_factory", "read_document_id", "ensure_document_id",
            "restore_failed", "dangling", "links")
    saved = {k: tiering._state.get(k) for k in keys}
    tiering._state.update(
        cfg={**tiering.DEFAULT_CFG, "enabled": True,
             "tiers": [{"name": "nvme", "path": str(tier), "ratio": 1, "speed_mbps": 3000}]},
        media_dir=str(media), db_factory=lambda: db, read_document_id=None,
        ensure_document_id=None, restore_failed=0, dangling=0, links={})
    os.makedirs(tiering._object_root(str(tier)), exist_ok=True)

    def add(rel, data=b"bytes"):
        p = media / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)

    def tier_it(rel):
        assert tiering._execute_move({"rel": rel, "to": 0, "size": 1, "indexed": False},
                                     tiering._state["cfg"], mbps=0)
        link = os.path.join(str(media), rel)
        assert os.path.islink(link)
        return link, os.path.realpath(link)

    def age(path, sec=7200):
        os.utime(path, (time.time() - sec, time.time() - sec))

    yield media, db, add, tier_it, age
    tiering._state.update(saved)


def test_sidecarless_file_is_relinked_from_the_manifest(lib):
    media, _db, add, tier_it, age = lib
    add("music/a/01.flac", b"flac bytes")
    link, obj = tier_it("music/a/01.flac")
    assert tiering._manifest_record(obj) == ("music/a/01.flac", None)
    os.remove(link)                                   # the link is lost
    age(obj)
    assert tiering.gc_orphans() == 0 and os.path.exists(obj)
    assert tiering.restore_orphans() == ["music/a/01.flac"]
    assert os.path.realpath(link) == obj


def test_restore_never_overwrites_and_never_deletes(lib):
    media, _db, add, tier_it, age = lib
    add("books/b.epub", b"old")
    link, obj = tier_it("books/b.epub")
    os.remove(link)
    add("books/b.epub", b"a different file now")     # the path was reused
    age(obj)
    assert tiering.restore_orphans() == []
    assert open(link, "rb").read() == b"a different file now"
    assert tiering.gc_orphans() == 0 and os.path.exists(obj)
    assert tiering._state["lost"] and tiering._state["lost"][0][0] == obj


def test_sha256_match_finds_objects_from_before_the_manifest(lib):
    media, db, _add, _tier_it, _age = lib
    data = b"picture bytes"
    obj = os.path.join(tiering._object_root(tiering._state["cfg"]["tiers"][0]["path"]),
                       "ab", "abababababababababababababababab.jpg")
    os.makedirs(os.path.dirname(obj), exist_ok=True)
    open(obj, "wb").write(data)
    db.execute("INSERT INTO files VALUES (?, ?)", ("trips/x.jpg", hashlib.sha256(data).hexdigest()))
    assert tiering.restore_orphans() == ["trips/x.jpg"]
    assert os.path.realpath(media / "trips" / "x.jpg") == obj
    assert tiering._manifest_record(obj)[0] == "trips/x.jpg"


def test_only_deliberate_deletes_free_an_object(lib):
    media, _db, add, tier_it, age = lib
    add("a.cue", b"cue")
    link, obj = tier_it("a.cue")
    tiering.safe_remove(link)                         # the app deletes the file
    assert not os.path.exists(obj) and tiering._manifest_record(obj) is None

    add("b.cue", b"cue2")
    link, obj = tier_it("b.cue")
    os.remove(link)
    tiering.discard(obj)                              # deleted on purpose, object left
    age(obj)
    assert tiering.restore_orphans() == []            # a tombstone is never relinked
    assert tiering.gc_orphans() == 1 and not os.path.exists(obj)


def test_a_link_in_the_trash_keeps_its_object(lib):
    media, _db, add, tier_it, age = lib
    add("pics/c.png", b"png")
    link, obj = tier_it("pics/c.png")
    binned = media / ".trash" / "item1" / "c.png"
    binned.parent.mkdir(parents=True)
    os.replace(link, binned)                          # what the trash bin does
    age(obj)
    assert tiering.gc_orphans() == 0 and os.path.exists(obj)
    assert tiering.restore_orphans() == []            # still referenced: not relinked
    assert not os.path.lexists(link)


def test_edits_rewrite_the_object_not_the_link(lib, tmp_path):
    media, _db, add, tier_it, _age = lib
    add("pics/d.png", b"v1")
    link, obj = tier_it("pics/d.png")
    assert tiering.write_target(link) == obj
    new = tmp_path / "d_new.png"
    new.write_bytes(b"v2 bytes")
    tiering.replace_content(str(new), link)
    assert os.path.islink(link) and os.path.realpath(link) == obj
    assert open(obj, "rb").read() == b"v2 bytes" and not new.exists()
    plain = add("pics/e.png")
    assert tiering.write_target(plain) == plain


def test_sync_records_links_made_before_the_manifest(lib):
    media, _db, _add, _tier_it, _age = lib
    obj = os.path.join(tiering._object_root(tiering._state["cfg"]["tiers"][0]["path"]),
                       "cd", "cdcd.mp3")
    os.makedirs(os.path.dirname(obj), exist_ok=True)
    open(obj, "wb").write(b"mp3")
    (media / "songs").mkdir()
    os.symlink(obj, media / "songs" / "s.mp3")
    assert tiering._manifest_record(obj) is None
    assert tiering.sync_manifest() == 1
    assert tiering._manifest_record(obj) == ("songs/s.mp3", None)


def test_metadata_swap_write_keeps_the_tier_link(lib):
    """An embedded-metadata edit used to replace the link with a full copy in media/."""
    from modules.metadata import custom_fields
    media, _db, add, tier_it, _age = lib
    add("pics/f.png", b"before")
    link, obj = tier_it("pics/f.png")
    err = custom_fields._swap_write(link, lambda p: open(p, "ab").write(b"+edit"), lambda p: None)
    assert err is None
    assert os.path.islink(link) and os.path.realpath(link) == obj
    assert open(obj, "rb").read() == b"before+edit"
    assert not [n for n in os.listdir(os.path.dirname(obj)) if n.endswith(".tmp")]


def test_a_repeated_document_id_is_not_used_to_place_a_file(lib, monkeypatch):
    """Two lost copies whose sidecars share a DocumentID: restore must not guess."""
    media, _db, _add, _tier_it, _age = lib
    ids = {}
    monkeypatch.setitem(tiering._state, "read_document_id",
                        lambda p: ids.get(os.path.basename(p)))
    for d in ("a", "b"):
        (media / d).mkdir()
        (media / d / "pic.xmp").write_text("<x/>")
        ids["pic.xmp"] = "shared-id"
    homes = tiering._homeless_sidecars(str(media))
    assert homes == {"sharedid": None}

def test_a_stuck_manifest_lock_does_not_stall_moves(lib, tmp_path):
    """A manifest whose lock never comes (a share whose byte-range locks don't work)
    used to cost sqlite's 60 s busy wait on every move: about a minute per file."""
    import subprocess, sys
    media, _db, add, tier_it, _age = lib
    root = tiering._object_root(tiering._state["cfg"]["tiers"][0]["path"])
    path = os.path.join(root, tiering.MANIFEST)
    sqlite3.connect(path).close()
    holder = subprocess.Popen([sys.executable, "-c",
        f"import sqlite3,time;c=sqlite3.connect({path!r});c.execute('BEGIN EXCLUSIVE');"
        "print('held',flush=True);time.sleep(120)"], stdout=subprocess.PIPE)
    try:
        assert holder.stdout.readline().strip() == b"held"
        for i in range(5):
            add(f"pics/{i}.jpg")
        t0 = time.time()
        for i in range(5):
            tier_it(f"pics/{i}.jpg")
        assert time.time() - t0 < 20
    finally:
        holder.kill()