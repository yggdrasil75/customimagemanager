"""! @file
@brief Lost and found: restore first; a lost tier file the library has no copy of is
moved into "Lost and Found/<tier>/" as a library link (bytes stay on the tier); a
spare copy of a library file is marked deleted; a file whose sha256 matches only
missing rows is left alone; the dry run changes nothing; a busy tiering run is
never interrupted."""
import hashlib
import logging
import os
import sqlite3
import types

import pytest

import tiering
from modules.lost_found import module as lfm


class _Host:
    def __init__(self, media, db):
        self.media_dir = str(media)
        self._db = db
        self.config = {"lostfound_folder": "Lost and Found", "lostfound_discard_duplicates": True}
        self.logger = logging.getLogger("lost_found_test")
        self.indexed = []
        self.core = types.SimpleNamespace(index_file=lambda rel, force=False: self.indexed.append(rel))

    def db(self):
        return self._db


@pytest.fixture
def env(tmp_path):
    media, tier = tmp_path / "media", tmp_path / "hdd"
    media.mkdir()
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.execute("CREATE TABLE files (rel_path TEXT PRIMARY KEY, sha256 TEXT)")
    db.executescript(lfm._DDL)
    keys = ("cfg", "media_dir", "db_factory", "read_document_id", "ensure_document_id",
            "restore_failed", "dangling", "links", "lost")
    saved = {k: tiering._state.get(k) for k in keys}
    saved_run = dict(tiering._state["run"])
    cfg = {**tiering.DEFAULT_CFG, "enabled": True,
           "tiers": [{"name": "hdd", "path": str(tier), "ratio": 1, "speed_mbps": 150}]}
    tiering._state.update(cfg=cfg, media_dir=str(media), db_factory=lambda: db,
                          read_document_id=None, ensure_document_id=None,
                          restore_failed=0, dangling=0, links={})
    orig_load = tiering.load_cfg
    tiering.load_cfg = lambda: cfg
    root = tiering._object_root(str(tier))

    def lost(name, data):
        p = os.path.join(root, name[:2], name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "wb").write(data)
        return p

    yield media, db, _Host(media, db), lost
    tiering.load_cfg = orig_load
    tiering._state.update(saved)
    tiering._state["run"].update(saved_run)


def test_unknown_file_is_moved_into_lost_and_found(env):
    media, _db, host, lost = env
    obj = lost("aaaa.flac", b"a song nobody has")
    rep = lfm.LostAndFound(host).scan(apply=True)
    assert rep["moved"] == 1 and rep["duplicates"] == 0
    link = media / "Lost and Found" / "hdd" / "aaaa.flac"
    assert os.path.islink(link) and os.path.realpath(link) == obj      # no copy made
    assert host.indexed == ["Lost and Found/hdd/aaaa.flac"]
    assert tiering._manifest_record(obj) == ("Lost and Found/hdd/aaaa.flac", None)
    assert lfm.LostAndFound(host).scan(apply=True)["moved"] == 0       # now a library file


def test_spare_copy_of_a_library_file_is_marked_deleted(env):
    media, _db, host, lost = env
    (media / "music").mkdir()
    (media / "music" / "song.flac").write_bytes(b"same bytes")        # no files row: size match
    obj = lost("bbbb.flac", b"same bytes")
    rep = lfm.LostAndFound(host).scan(apply=True)
    assert rep["duplicates"] == 1 and rep["moved"] == 0
    assert rep["items"][0]["match"] == "music/song.flac"
    assert tiering._manifest_record(obj)[1]                            # tombstoned
    assert os.path.exists(obj)                                          # gc's job, not ours


def test_spare_copy_is_only_reported_when_discarding_is_off(env):
    media, _db, host, lost = env
    (media / "x.jpg").write_bytes(b"pic")
    obj = lost("cccc.jpg", b"pic")
    host.config["lostfound_discard_duplicates"] = False
    rep = lfm.LostAndFound(host).scan(apply=True)
    assert rep["items"][0]["action"] == "duplicate"
    assert tiering._manifest_record(obj) is None or not tiering._manifest_record(obj)[1]


def test_trash_copy_is_not_a_match(env):
    media, _db, host, lost = env
    (media / ".trash" / "i1").mkdir(parents=True)
    (media / ".trash" / "i1" / "x.jpg").write_bytes(b"binned")
    lost("dddd.jpg", b"binned")
    assert lfm.LostAndFound(host).scan(apply=True)["moved"] == 1


def test_several_missing_homes_leave_it_in_place(env):
    media, db, host, lost = env
    data = b"twin"
    sha = hashlib.sha256(data).hexdigest()
    db.executemany("INSERT INTO files VALUES (?, ?)", [("a/1.jpg", sha), ("b/1.jpg", sha)])
    obj = lost("eeee.jpg", data)
    rep = lfm.LostAndFound(host).scan(apply=True)
    assert rep["ambiguous"] == 1 and rep["moved"] == 0
    assert not os.path.exists(media / "Lost and Found")
    assert os.path.exists(obj)


def test_dry_run_changes_nothing(env):
    media, _db, host, lost = env
    obj = lost("ffff.cue", b"cue sheet")
    rep = lfm.LostAndFound(host).scan(apply=False)
    assert rep["moved"] == 1 and rep["items"][0]["action"] == "would_move"
    assert not os.path.exists(media / "Lost and Found")
    assert tiering._manifest_record(obj) is None


def test_waits_for_a_running_rebalance(env):
    _media, _db, host, lost = env
    lost("gggg.mp3", b"x")
    tiering._state["run"].update(active=True, phase="moving")
    rep, err = lfm.LostAndFound(host).run(apply=True)
    assert rep is None and "busy" in err
    assert tiering._state["run"]["phase"] == "moving"                  # untouched


def test_module_loads_in_the_app(client):
    j = client.get("/api/lost_found/status").get_json()
    assert j["success"] and "rows" in j["view"]