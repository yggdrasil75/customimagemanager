"""! @file
@brief Modules' own files on the tiers (host.register_storage): browser video copies and
database backups move, stay usable, are deleted with their object and are relinked after a
lost link; and what the usage says each tier holds."""
import os
import sqlite3

import pytest

import tiering
from modules.backup import module as backup
from modules.encoding import playback

BACKUP = ".backups/library-20260101-000001.db"


@pytest.fixture
def lib(tmp_path, monkeypatch):
    """! @brief Two tiers, one library video, its browser copy and a database backup."""
    media = tmp_path / "media"
    pb = playback.Playback(str(media))
    copy = ".cim/play/%s-1.mp4" % pb._stem("v.mov")
    for rel, size in (("v.mov", 9000), (copy, 1000), (copy + ".part", 5)):
        (media / rel).parent.mkdir(parents=True, exist_ok=True)
        (media / rel).write_bytes(b"x" * size)
    (media / ".backups").mkdir()
    con = sqlite3.connect(str(media / BACKUP))
    con.execute("CREATE TABLE files (rel_path TEXT)")
    con.commit()
    con.close()
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE files (rel_path TEXT, media_kind TEXT, duration REAL)")
    db.execute("INSERT INTO files VALUES ('v.mov', 'video', 10)")

    def no_sidecar(*a):
        raise AssertionError("a module's file got a DocumentID")
    keep = ("cfg", "media_dir", "db_factory", "links", "read_document_id", "ensure_document_id", "lost")
    saved = {k: tiering._state.get(k) for k in keep}
    tiering._state.update(
        cfg={**tiering.DEFAULT_CFG, "enabled": True, "tiers": [
            {"name": "fast", "path": str(tmp_path / "fast"), "ratio": 50, "speed_mbps": 500},
            {"name": "slow", "path": str(tmp_path / "slow"), "ratio": 50, "speed_mbps": 100}]},
        media_dir=str(media), db_factory=lambda: db, links=None,
        read_document_id=lambda p: "abc123" if p.endswith("v.mov") else no_sidecar(),
        ensure_document_id=lambda p, i=None: "abc123" if p.endswith("v.mov") else no_sidecar())
    monkeypatch.setattr(tiering, "_STORAGE", {})
    tiering.register_storage(".cim/play", "copies", "encoding", lambda: pb.tier_files({"v.mov": 10}))
    tiering.register_storage(".backups", "system", "backup", lambda: [{"rel": BACKUP, "slowest": True}])
    tiering.usage_reset()
    yield media, pb, copy
    tiering._state.update(saved)
    tiering.usage_reset()


def _move_all():
    cfg = tiering._state["cfg"]
    moves, _ = tiering.plan(aggressive=True)
    for m in moves:
        assert tiering._execute_move(m, cfg, mbps=0), m
    return {m["rel"]: m["to"] for m in moves}


def test_copies_are_weighed_as_videos_and_backups_go_to_the_slowest(lib):
    _media, _pb, copy = lib
    got = {f["rel"]: f for f in tiering._collect_files(tiering._state["db_factory"](), str(_media),
                                                       tiering._state["cfg"])}
    assert set(got) == {"v.mov", copy, BACKUP}
    assert got[copy]["streamed"] and got[copy]["bitrate"] == pytest.approx(1000 * 8 / 10 / 1e6)
    assert _move_all()[BACKUP] == 1


def test_a_backup_on_a_faster_tier_moves_down_without_an_imbalance(lib):
    cfg = tiering._state["cfg"]
    assert tiering._execute_move({"rel": BACKUP, "to": 0, "size": 1, "indexed": False}, cfg, mbps=0)
    moves, _ = tiering.plan(aggressive=False)
    assert {m["rel"]: m["to"] for m in moves}[BACKUP] == 1


def test_tiered_ones_still_work_and_go_with_their_object(lib):
    media, pb, copy = lib
    _move_all()
    assert tiering.adopt_ids() == 0 and not list(media.rglob("*.xmp"))
    folder = str(media / ".backups")
    path = str(media / BACKUP)
    assert os.path.islink(path) and backup.verify_copy(path) == (True, "")
    assert [b["name"] for b in backup.list_backups(folder)] == [os.path.basename(BACKUP)]
    objects = {os.path.realpath(media / r) for r in (copy, BACKUP)}
    pb.drop("v.mov")
    newer = media / ".backups" / "library-20260102-000001.db"
    newer.write_bytes(b"x")
    assert backup.prune(folder, 1) == [os.path.basename(BACKUP)]
    assert not os.path.lexists(media / copy) and not os.path.lexists(path)
    assert not any(os.path.exists(o) for o in objects)


def test_lost_links_are_restored_from_the_manifest(lib):
    media, _pb, copy = lib
    _move_all()
    for rel in (copy, BACKUP):
        os.remove(media / rel)
    assert set(tiering.restore_orphans()) == {copy, BACKUP}
    assert backup.verify_copy(str(media / BACKUP)) == (True, "")


def test_usage_says_what_each_tier_holds(lib):
    media, _pb, copy = lib
    _move_all()
    stray = os.path.join(tiering._object_root(tiering._state["cfg"]["tiers"][0]["path"]), "zz", "zz.jxl")
    os.makedirs(os.path.dirname(stray))
    with open(stray, "wb") as f:
        f.write(b"x" * 77)
    u = tiering.usage()
    held = {}
    for t in u["tiers"]:
        assert sum(p["bytes"] for p in t["parts"]) == t["bytes"] and t["drive"]["total"] > 0
        for p in t["parts"]:
            held[p["id"]] = held.get(p["id"], 0) + p["bytes"]
    assert held["video"] == 9000 and held["copies/video"] == 1000 and held["unlinked"] == 77
    assert held["module/backup"] == os.path.getsize(media / BACKUP)
    assert u["library"] == 9000


def test_an_object_moved_during_the_walk_is_not_unlinked(lib):
    _media, _pb, _copy = lib
    _move_all()
    for t in tiering._state["cfg"]["tiers"]:
        root = tiering._object_root(t["path"])
        part_of = tiering._object_parts(root, {}, {})
        assert "unlinked" not in {part_of(p) for p in tiering._store_objects({"tiers": [t]})}


def test_modules_say_what_a_folder_is_and_tiering_does_the_rest(lib, monkeypatch):
    """A library section or a folder a module registers shows by itself, broken down by what is
    in it; nothing about it is written in tiering, and no module names a color."""
    mt = tiering.mt
    monkeypatch.setattr(mt, "_LIBRARY_SECTIONS", {})
    for sid in ("tv", "music", "books", "movies", "anime"):
        mt.register_library_section(sid, label=sid.upper(), kinds={"video"})
    tiering.register_storage(".comiccache", "copies", "comics")
    tiering.register_storage(".kept", "originals", "fixer")
    tiering.register_storage(".notes", "system", "notes")
    want = {"anime/a.mkv": "section/anime", "users/ann/tv/z.mkv": "section/tv", "trip/a.mp4": "video",
            "trip/a.jpg": "image", "trip/a.xmp": "sidecars", "trip/a.bin": "other",
            ".comiccache/x.flac": "copies/audio", ".comiccache/x.mp4": "copies/video",
            ".kept/a.cr2": "originals/raw", ".kept/a.jpg": "originals/image", ".raws/r.cr2": "originals/raw",
            ".notes/x": "module/notes", ".whatever/x": "app_other"}
    assert {rel: tiering._file_part(rel) for rel in want} == want
    groups = tiering.storage_groups([{"id": i, "files": 1, "bytes": 10} for i in sorted(set(want.values()))])
    assert [g["id"] for g in groups] == ["files", "library", "originals", "copies", "system", "unknown"]
    shades = [tiering._part_info("section/" + s)["shade"] for s in mt.library_sections()]
    assert len(set(shades)) == 5
    with pytest.raises(ValueError):
        tiering.register_storage(".x", "pink", "x")


def test_status_gives_every_front_end_the_same_disks(lib):
    _move_all()
    tiering.usage()
    st = tiering.status()
    assert [d["name"] for d in st["disks"]] == ["media/", "fast", "slow"]
    assert sum(d["bytes"] for d in st["disks"]) == tiering.usage()["total"]
    for d in st["disks"]:
        assert sum(g["bytes"] for g in d["groups"]) == d["bytes"]


def test_the_desktop_app_mixes_the_colors_as_the_page_does():
    pytest.importorskip("dearpygui")
    from desktop import storage, theme
    look = theme.Look()
    red = tiering.STORAGE_GROUPS["library"][1]
    assert look.storage(red) == (0xef, 0x44, 0x44)
    assert look.storage(red, ("#000000", 50)) == (120, 34, 34)
    disk = {"bytes": 50, "target": 25, "drive": {"total": 100}, "groups": [
        {"color": red, "parts": [{"bytes": 50, "shade": ("#000000", 0)}]}]}
    assert storage.segments(disk, look, 200) == ([(0.0, 100.0, (0xef, 0x44, 0x44))], 50.0)


def test_link_targets_match_with_the_windows_prefix(lib, monkeypatch):
    """os.readlink gives \\\\?\\-prefixed paths on Windows; the usage still tells what an object is."""
    _move_all()
    real = os.readlink
    plain = lambda p: real(p).removeprefix("\\\\?\\")
    monkeypatch.setattr(os, "readlink", lambda p: "\\\\?\\" + plain(p))
    held = {p["id"] for t in tiering.usage()["tiers"] for p in t["parts"]}
    assert "unlinked" not in held and {"video", "copies/video", "module/backup"} <= held
    monkeypatch.setattr(os, "readlink", lambda p: "\\\\?\\UNC\\nas\\pool\\x")
    assert tiering._link_target("l").endswith("\\\\nas\\pool\\x")