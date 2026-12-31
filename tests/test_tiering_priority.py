"""! @file
@brief How urgent moving files is (tiering.priority_for), and that a full media/ disk is emptied
at once: no idle wait, no throttle, only files that leave it."""
import threading
import time
from types import SimpleNamespace

import pytest

import tiering


@pytest.mark.parametrize("used,misplaced,want", [
    (0.005, 0.005, 10), (0.02, 0, 9), (0.5, 0, 5), (0.8, 0, 3), (0.985, 0, 2), (0.995, 0, 1), (1, 1, 1),
    (0, 0.01, 9), (0, 0.5, 7), (0, 1, 5), (0.8, 1, 3)])
def test_priority(used, misplaced, want):
    assert tiering.priority_for(used, misplaced) == want


def test_it_only_gets_more_urgent_as_the_disk_fills():
    levels = [tiering.priority_for(i / 1000, 0) for i in range(1001)]
    assert levels == sorted(levels, reverse=True) and set(levels) == set(range(1, 11))


@pytest.fixture
def store(monkeypatch, tmp_path):
    """! @brief Tiering with a full disk of its own: tier 0 is on the media/ disk, tier 1 is not."""
    for d in ("media", "near", "far"):
        (tmp_path / d).mkdir()
    cfg = {**tiering.DEFAULT_CFG, "enabled": True, "tiers": [
        {"name": n, "path": str(tmp_path / n), "ratio": 1, "speed_mbps": 100} for n in ("near", "far")]}
    keep = ("cfg", "media_dir", "looked", "files", "misplaced", "planned_at", "at_most", "full", "get_last_activity", "run")
    saved = {k: tiering._state[k] for k in keep}
    tiering._state.update(cfg=cfg, media_dir=str(tmp_path / "media"), looked=-1e9, full=False, files=100, misplaced=0,
                          planned_at=tiering.time.monotonic(), at_most=10, get_last_activity=tiering.time.time,
                          run={**saved["run"], "active": False, "done": 0, "errors": 0, "moved_bytes": 0,
                               "cancel": False, "force": False})
    disk = SimpleNamespace(used=995, free=5, total=1000)
    monkeypatch.setattr(tiering.shutil, "disk_usage", lambda p: disk)
    monkeypatch.setattr(tiering, "load_cfg", lambda: cfg)
    real = tiering.os.stat
    monkeypatch.setattr(tiering.os, "stat", lambda p, **k: SimpleNamespace(st_dev=2)
                        if str(p).endswith("far") else real(p, **k))
    yield cfg, disk
    tiering._state.update(saved)


def test_only_files_that_leave_the_full_disk_move_biggest_first(store):
    cfg, _disk = store
    moves = [{"rel": "a", "from": None, "to": 1, "size": 1}, {"rel": "b", "from": None, "to": 0, "size": 9},
             {"rel": "c", "from": 0, "to": 1, "size": 5}, {"rel": "d", "from": 1, "to": 0, "size": 9}]
    assert [m["rel"] for m in tiering._leaving(moves, cfg)] == ["c", "a"]


def test_a_full_disk_waits_for_nobody_and_is_not_throttled(store, monkeypatch):
    cfg, disk = store
    speeds = []
    monkeypatch.setattr(tiering, "_execute_move", lambda mv, cfg, mbps=None: speeds.append(mbps) or True)
    run = tiering._state["run"]
    move = {"rel": "a", "from": None, "to": 1, "size": 1}
    assert tiering._due() and tiering.priority() == 1
    assert tiering._run_moves([move], cfg, run, False, True) and speeds == [0]
    assert tiering._run_moves([move], cfg, run, False) and speeds == [0]
    disk.used, disk.free = 900, 100
    assert tiering._run_moves([move], cfg, run, False) and speeds == [0, None]
    disk.used, disk.free = 1, 999
    monkeypatch.setattr(tiering.thread_manager, "rest", lambda s: run.update(cancel=True))
    assert not tiering._run_moves([move], cfg, run, False) and speeds == [0, None]


def test_a_full_disk_nothing_can_leave_is_not_planned_every_minute(store):
    def due(ago):
        tiering._state["looked"] = tiering.time.monotonic() - ago
        return tiering._due()
    assert due(120) and not due(120) and due(700)
    tiering._state["run"]["done"] = 3
    assert due(120)


def test_rebalance_now_is_live(store):
    _cfg, disk = store
    disk.used, disk.free = 1, 999
    assert tiering.priority() == 10
    tiering._state["at_most"] = 3
    assert tiering.priority() == 3


def test_measuring_does_not_wait_for_a_long_live_job(store, monkeypatch):
    """A rebalance of a filling disk is a live job for hours: Settings -> Storage is measured
    beside it, not after it."""
    monkeypatch.setattr(tiering, "MEASURE_WAIT_SECONDS", 0.3, raising=False)
    monkeypatch.setattr(tiering, "_usage_cache", {"at": 0.0, "value": None})
    monkeypatch.setattr(tiering, "_status_cache", {"at": 0.0, "stats": []})
    monkeypatch.setattr(tiering, "plan", lambda *a, **k: ([], [{"name": "near"}]))
    done, started = threading.Event(), threading.Event()

    def rebalancing():
        with tiering.thread_manager.task("storage_tiering", priority=2):
            started.set()
            done.wait(30)
    t = threading.Thread(target=rebalancing)
    t.start()
    try:
        assert started.wait(5)
        tiering._status_stats(0)
        tiering._refresh_usage_bg()
        assert tiering._status_lock.locked() and tiering._usage_bg["running"]
        end = time.monotonic() + 5
        while time.monotonic() < end and (tiering._status_lock.locked() or tiering._usage_bg["running"]):
            time.sleep(0.05)
        assert not tiering._status_lock.locked() and not tiering._usage_bg["running"]
        assert tiering._status_cache["stats"] == [{"name": "near"}] and tiering._usage_cache["value"]
    finally:
        done.set()
        t.join(5)