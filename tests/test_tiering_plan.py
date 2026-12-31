"""! @file
@brief Where tiering.plan() puts files. NVMe / SSD / HDD: the tiers fill fastest first -
pictures smallest first (a user-rated one ahead, an AI score does not count), then videos
densest first, so small pictures land on the NVMe, larger ones and Blu-ray rips on the SSD
and DVD rips on the HDD; no file takes more than MAX_FILE_SHARE of a tier; a tier never
takes more than its disk can hold."""
import pytest

import tiering

MB = 1_000_000


def _f(rel, size_mb, kind="image", bitrate=None, priority=0, cur=None, pages=None):
    return {"rel": rel, "abs": rel, "size": size_mb * MB, "kind": kind, "bitrate": bitrate,
            "priority": priority, "cur": cur, "indexed": True,
            "streamed": kind == "video" or bitrate is not None,
            "view": size_mb * MB / pages if pages else size_mb * MB}


@pytest.fixture
def plan(monkeypatch, tmp_path):
    files, caps = [], {}
    saved = {k: tiering._state.get(k) for k in ("cfg", "media_dir", "db_factory")}
    tiering._state.update(
        cfg={**tiering.DEFAULT_CFG, "enabled": True,
             "tiers": [{"name": "nvme", "path": str(tmp_path / "n"), "ratio": 1, "speed_mbps": 3000},
                       {"name": "ssd", "path": str(tmp_path / "s"), "ratio": 3, "speed_mbps": 500},
                       {"name": "hdd", "path": str(tmp_path / "h"), "ratio": 6, "speed_mbps": 150}]},
        media_dir=str(tmp_path), db_factory=lambda: None)
    monkeypatch.setattr(tiering, "_collect_files", lambda db, media_dir, cfg: list(files))
    monkeypatch.setattr(tiering, "_tier_capacity", lambda i, cfg, fs: caps.get(i))
    monkeypatch.setattr(tiering, "_walk_usage", lambda root, prog=None: (0, 0))

    def run(aggressive=True):
        moves, stats = tiering.plan(aggressive=aggressive)
        return {m["rel"]: m["to"] for m in moves}, stats
    yield files, caps, run
    tiering._state.update(saved)


def _library(files):
    files += [_f("small%d.jpg" % i, 1) for i in range(200)]                    # 200 MB
    files += [_f("large%d.tif" % i, 10) for i in range(50)]                    # 500 MB
    files += [_f("bluray%d.mkv" % i, 300, "video", bitrate=40) for i in range(4)]
    files += [_f("dvd%d.mkv" % i, 500, "video", bitrate=5) for i in range(6)]


def test_small_pictures_fastest_bluray_ssd_dvd_hdd(plan):
    files, _caps, run = plan
    _library(files)
    to, _ = run()
    assert {to["small%d.jpg" % i] for i in range(200)} == {0}
    assert {to["bluray%d.mkv" % i] for i in range(4)} == {1}
    assert {to["dvd%d.mkv" % i] for i in range(6)} == {2}
    large = [to["large%d.tif" % i] for i in range(50)]
    assert set(large) <= {0, 1} and 1 in large               # the larger ones spill to the SSD


def test_one_big_file_never_fills_a_tier(plan):
    files, _caps, run = plan
    files += [_f("small%d.jpg" % i, 1) for i in range(10)]
    files.append(_f("uhd.mkv", 900, "video", bitrate=80))     # the densest video there is
    files += [_f("dvd%d.mkv" % i, 400, "video", bitrate=5) for i in range(5)]
    to, stats = run()
    # NVMe room is a tenth of ~2.9 GB: the UHD rip would be ~3x it; the SSD's 0.87 GB
    # can't take it either (> MAX_FILE_SHARE): it goes to the HDD, slower than it wants
    assert to["uhd.mkv"] == 2
    assert stats[0]["planned_bytes"] <= stats[0]["budget_bytes"]


def test_a_module_priority_goes_first(plan):
    files, _caps, run = plan
    _library(files)
    files.append(_f("favourite.tif", 40, priority=2.5))      # big, but a module ranks it up
    to, _ = run()
    assert to["favourite.tif"] == 0


def test_collect_files_sums_the_priority_hooks(tmp_path, monkeypatch):
    """Tiering knows no ratings: modules rank files through register_priority (the rating
    module: stars - 2.5), and a failing hook is skipped."""
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE files (rel_path TEXT, media_kind TEXT, duration REAL)")
    for n in ("a.jpg", "b.jpg"):
        (tmp_path / n).write_bytes(b"x")
        db.execute("INSERT INTO files VALUES (?, 'image', NULL)", (n,))
    cfg = {**tiering.DEFAULT_CFG, "tiers": []}
    monkeypatch.setattr(tiering, "_priority_hooks", [])
    got = {f["rel"]: f["priority"] for f in tiering._collect_files(db, str(tmp_path), cfg)}
    assert got == {"a.jpg": 0, "b.jpg": 0}                  # no module: no opinion
    asked = []

    def stars(rels):
        asked.append(sorted(rels))
        return {"a.jpg": 2.5}

    def boom(rels):
        raise RuntimeError("down")
    tiering.register_priority(stars)
    tiering.register_priority(stars)                         # twice: once
    tiering.register_priority(boom)
    tiering.register_priority(lambda rels: {"a.jpg": 1, "b.jpg": -1})
    got = {f["rel"]: f["priority"] for f in tiering._collect_files(db, str(tmp_path), cfg)}
    assert got == {"a.jpg": 3.5, "b.jpg": -1}
    assert asked == [["a.jpg", "b.jpg"]]


def test_a_tier_never_takes_more_than_its_disk(plan):
    files, caps, run = plan
    _library(files)
    caps[0] = 50 * MB                                         # the NVMe is nearly full
    to, stats = run()
    assert stats[0]["budget_bytes"] <= 50 * MB
    assert stats[0]["planned_bytes"] <= 50 * MB
    assert sum(1 for i in range(200) if to["small%d.jpg" % i] == 0) == 50


def test_hints_from_the_modules_that_own_the_files(monkeypatch, tmp_path):
    """Songs get their bitrate from the music module, books and comic archives their
    bytes per page from the books / comics modules, all through media_types.tier_hints."""
    import sqlite3
    import media_types as mt
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE files (rel_path TEXT, media_kind TEXT, duration REAL)")
    for n in ("a.jpg", "lossless.flac", "lossy.mp3", "novel.epub", "comic.cbz"):
        (tmp_path / n).write_bytes(b"x" * 10)
    db.execute("INSERT INTO files VALUES ('a.jpg', 'image', NULL)")
    monkeypatch.setattr(tiering, "_unindexed_files", lambda m, c, k: [
        ("lossless.flac", "audio"), ("lossy.mp3", "audio"), ("novel.epub", "book"), ("comic.cbz", "book")])
    monkeypatch.setitem(mt._MEDIA_TYPES, "audio", {"tier_hint": [
        lambda rels: {"lossless.flac": {"mbps": 0.9}, "lossy.mp3": {"mbps": 0.32}}]})
    monkeypatch.setitem(mt._MEDIA_TYPES, "book", {"tier_hint": [
        lambda rels: {"novel.epub": {"view_bytes": 3000}},           # the books module
        lambda rels: {"comic.cbz": {"view_bytes": 900000}}]})        # the comics module
    cfg = {**tiering.DEFAULT_CFG, "tiers": []}
    got = {f["rel"]: (f["streamed"], f["bitrate"], f["view"])
           for f in tiering._collect_files(db, str(tmp_path), cfg)}
    assert got == {"a.jpg": (False, None, 10), "lossless.flac": (True, 0.9, 10),
                   "lossy.mp3": (True, 0.32, 10), "novel.epub": (False, None, 3000),
                   "comic.cbz": (False, None, 900000)}


def test_text_books_fast_comics_slower(plan):
    files, _caps, run = plan
    # the novels are the BIGGER files: by size the comics would go first; per page they don't
    files += [_f("novel%d.pdf" % i, 20, "book", pages=4000) for i in range(5)]     # 100 MB, 5 KB/page
    files += [_f("comic%d.cbz" % i, 10, "book", pages=5) for i in range(90)]       # 900 MB, 2 MB/page
    to, _ = run()
    assert {to["novel%d.pdf" % i] for i in range(5)} == {0}
    assert 0 not in {to["comic%d.cbz" % i] for i in range(90)}


def test_flac_before_mp3_after_pictures(plan):
    files, _caps, run = plan
    files += [_f("p%d.jpg" % i, 1) for i in range(100)]                          # 100 MB
    files += [_f("flac%d.flac" % i, 30, "audio", bitrate=0.9) for i in range(10)]  # 300 MB
    files += [_f("mp3%d.mp3" % i, 8, "audio", bitrate=0.32) for i in range(75)]    # 600 MB
    to, _ = run()
    assert {to["p%d.jpg" % i] for i in range(100)} == {0}
    assert {to["flac%d.flac" % i] for i in range(10)} == {1}
    assert {to["mp3%d.mp3" % i] for i in range(75)} == {2}

def test_pin_tiered_empties_media_into_the_room_left(plan):
    """First pass of a rebalance: nvme and ssd are over budget, but nothing leaves them;
    media/ files go to the tiers that still have room (hdd, then backup-like slowest)."""
    files, caps, run = plan
    files += [_f("n1", 300, cur=0), _f("s1", 900, cur=1),           # over their budgets
              _f("m1", 10), _f("m2", 20), _f("m3", 30)]               # still in media/
    caps.update({0: 100 * MB, 1: 300 * MB})
    moves, _ = tiering.plan(aggressive=True, pin_tiered=True)
    assert {m["rel"]: m["to"] for m in moves} == {"m1": 2, "m2": 2, "m3": 2}
    assert all(m["from"] is None for m in moves)
    # the second pass may then rebalance the tiers themselves
    moved, _ = run()
    assert "n1" in moved or "s1" in moved


def test_gc_keeps_orphans_when_media_disk_is_full(monkeypatch, tmp_path):
    """With media/ full a link can fail to be made: an unreferenced object may be the only
    copy of a file, so gc deletes nothing."""
    import os, time
    from collections import namedtuple
    DU = namedtuple("DU", "total used free")
    obj_dir = tmp_path / "n" / tiering.OBJECT_DIR / "ab"
    obj_dir.mkdir(parents=True)
    obj = obj_dir / "abcd.flac"
    obj.write_bytes(b"only copy")
    old = time.time() - 7200
    os.utime(obj, (old, old))
    saved = {k: tiering._state.get(k) for k in ("cfg", "media_dir", "restore_failed", "dangling")}
    tiering._state.update(cfg={**tiering.DEFAULT_CFG, "enabled": True,
                               "tiers": [{"name": "n", "path": str(tmp_path / "n"),
                                          "ratio": 1, "speed_mbps": 1}]},
                          media_dir=str(tmp_path / "media"), restore_failed=0, dangling=0)
    (tmp_path / "media").mkdir()
    try:
        monkeypatch.setattr(tiering.shutil, "disk_usage", lambda p: DU(2516e9, 2496e9, 20e9))
        assert tiering.gc_orphans() == 0 and obj.exists()
        monkeypatch.setattr(tiering.shutil, "disk_usage", lambda p: DU(2516e9, 1000e9, 1516e9))
        tiering._state["restore_failed"] = 3
        assert tiering.gc_orphans() == 0 and obj.exists()
        tiering._state["restore_failed"] = 0
        # room and nothing failed: still kept - nothing says it was deleted on purpose
        assert tiering.gc_orphans() == 0 and obj.exists()
        tiering.discard(str(obj))                                 # a tombstone
        assert tiering.gc_orphans() == 1 and not obj.exists()
    finally:
        tiering._state.update(saved)


def test_a_share_a_disk_cannot_take_goes_to_the_tiers_with_room():
    got = tiering._budgets(3797, [20, 10, 35, 35], [233, 347, 9000, 9000])
    assert got == [233, 347, 1608.5, 1608.5]
    assert tiering._budgets(100, [1, 1, 2], [None] * 3) == [25, 25, 50]
    assert tiering._budgets(100, [1, 1, 2], [10, 30, 40]) == [10, 30, 40]
    assert tiering._budgets(100, [1, 1, 2], [10, 35, None]) == [10, 30, 60]
    assert tiering._budgets(100, [0, 1], [None, None]) == [0, 100]


def test_full_fast_disks_do_not_make_the_slow_tiers_look_over(plan):
    files, caps, run = plan
    files += [_f("n%d" % i, 1, cur=0) for i in range(50)]
    files += [_f("h%d" % i, 10, cur=2) for i in range(90)]
    files += [_f("m%d" % i, 10) for i in range(5)]
    caps.update({0: 50 * MB, 1: 100 * MB})
    _, stats = run()
    assert sum(s["budget_bytes"] for s in stats) == sum(f["size"] for f in files)
    assert all(s["planned_bytes"] <= s["budget_bytes"] for s in stats)


def test_a_move_waits_for_room_on_its_disk(monkeypatch):
    cfg = {"tiers": [{"path": "/a"}, {"path": "/b"}]}
    free, done = {0: 0, 1: 100}, []

    def move(mv, cfg, mbps=None):
        done.append(mv["rel"])
        free[mv["to"]] -= mv["size"]
        if mv["from"] is not None:
            free[mv["from"]] += mv["size"]
        return True
    monkeypatch.setattr(tiering, "_execute_move", move)
    monkeypatch.setattr(tiering, "_has_room", lambda mv, cfg: free[mv["to"]] > mv["size"])
    monkeypatch.setattr(tiering, "_disk_full", lambda: False)
    run = {"cancel": False, "done": 0, "errors": 0, "moved_bytes": 0, "planned": 3}
    moves = [{"rel": "in", "from": None, "to": 0, "size": 10}, {"rel": "out", "from": 0, "to": 1, "size": 20},
             {"rel": "huge", "from": None, "to": 0, "size": 500}]
    assert tiering._run_moves(moves, cfg, run, True)
    assert done == ["out", "in"]
    assert (run["done"], run["errors"], run["planned"]) == (2, 0, 2)


def _follow(moves, files, budgets):
    """! @brief The lowest share of its budget each tier fell to while `moves` ran, and the last."""
    held = [sum(f["size"] for f in files if f["cur"] == i) for i in range(len(budgets))]
    low = [h / b for h, b in zip(held, budgets)]
    for m in moves:
        held[m["from"]] -= m["size"]
        held[m["to"]] += m["size"]
        low = [min(a, h / b) for a, h, b in zip(low, held, budgets)]
    return low, [h / b for h, b in zip(held, budgets)]


@pytest.mark.parametrize("aggressive", [False, True])
def test_a_tier_does_not_run_low_while_it_waits_for_its_files(plan, monkeypatch, aggressive):
    """The SSD both gives files to the NVMe and gets files from the HDD. Whatever order the
    library lists them in, it gets before it gives below its target."""
    files, _caps, _run = plan
    files += [_f("v%03d.mkv" % i, 10, "video", bitrate=100 - i * 0.1) for i in range(400)]
    for i, f in enumerate(files):
        f["cur"] = 1 if i < 120 else 2
    monkeypatch.setattr(tiering, "_tier_usage_bytes",
                        lambda i, cfg: sum(f["size"] for f in files if f["cur"] == i))
    moves, stats = tiering.plan(aggressive=aggressive)
    budgets = [t["budget_bytes"] for t in stats]
    assert any(m["from"] == 1 for m in moves) and any(m["to"] == 1 for m in moves)
    assert "must" not in moves[0]
    low, end = _follow(moves, files, budgets)
    assert low[1] > 0.94 and low[2] > 0.94
    assert all(0.94 < e < 1.06 for e in end), "one run gets every tier to its target"


def test_a_short_tier_keeps_its_files_until_it_is_refilled():
    """A scheduled run leaves a move out of a tier under its goal for later, unless the file
    has to go (too slow there)."""
    def mv(rel, a, b, must=False):
        return {"rel": rel, "from": a, "to": b, "size": 10, "must": must}
    goal, held = [100, 100, 100], [100, 50, 150]
    order = lambda moves, floor: [m["rel"] for m in tiering._in_order(moves, held, goal, floor)]
    assert order([mv("out", 1, 0), mv("slow", 1, 0, True)], 0.95) == ["slow"]
    assert order([mv("out", 1, 0), mv("in", 2, 1)], 0.0) == ["in", "out"]
    assert order([mv("in", 2, 1), {"rel": "new", "from": None, "to": 1, "size": 10}], 0.95) == ["new", "in"]