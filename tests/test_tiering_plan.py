"""! @file
@brief Where tiering.plan() puts files. NVMe / SSD / HDD: the tiers fill fastest first -
pictures smallest first (a user-rated one ahead, an AI score does not count), then videos
densest first, so small pictures land on the NVMe, larger ones and Blu-ray rips on the SSD
and DVD rips on the HDD; no file takes more than MAX_FILE_SHARE of a tier; a tier never
takes more than its disk can hold."""
import pytest

import tiering

MB = 1_000_000


def _f(rel, size_mb, kind="image", bitrate=None, stars=None, cur=None, pages=None):
    return {"rel": rel, "abs": rel, "size": size_mb * MB, "kind": kind, "bitrate": bitrate,
            "stars": tiering.UNRATED_STARS if stars is None else stars, "cur": cur, "indexed": True,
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


def test_user_rating_counts_ai_score_does_not(plan):
    files, _caps, run = plan
    _library(files)
    files.append(_f("favourite.tif", 40, stars=5))            # big, but the user loves it
    to, _ = run()
    assert to["favourite.tif"] == 0
    # an AI quality score is not even read: _collect_files fills "stars" from rating
    # only where rating_user = 1 (see test below)


def test_collect_files_reads_only_user_ratings(tmp_path):
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE files (rel_path TEXT, media_kind TEXT, duration REAL, rating INTEGER, "
               "rating_user INTEGER, iqa_score REAL)")
    (tmp_path / "a.jpg").write_bytes(b"x")
    (tmp_path / "b.jpg").write_bytes(b"x")
    db.execute("INSERT INTO files VALUES ('a.jpg', 'image', NULL, 5, 1, 1.0)")
    db.execute("INSERT INTO files VALUES ('b.jpg', 'image', NULL, 4, 0, 5.0)")    # rating from AI
    cfg = {**tiering.DEFAULT_CFG, "tiers": []}
    got = {f["rel"]: f["stars"] for f in tiering._collect_files(db, str(tmp_path), cfg)}
    assert got == {"a.jpg": 5, "b.jpg": tiering.UNRATED_STARS}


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
    db.execute("CREATE TABLE files (rel_path TEXT, media_kind TEXT, duration REAL, rating INTEGER, "
               "rating_user INTEGER)")
    for n in ("a.jpg", "lossless.flac", "lossy.mp3", "novel.epub", "comic.cbz"):
        (tmp_path / n).write_bytes(b"x" * 10)
    db.execute("INSERT INTO files VALUES ('a.jpg', 'image', NULL, NULL, 0)")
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