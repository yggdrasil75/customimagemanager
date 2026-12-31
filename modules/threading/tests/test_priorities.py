"""! @file
@brief Job priorities (0-10): who starts first, who pauses for whom, what an admin's change
does, and the lock that lends its holder a waiter's priority."""
import threading
import time

import pytest


def _wait(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end and not pred():
        time.sleep(0.01)
    return pred()


@pytest.fixture
def tm(app):
    """! @brief A manager of its own: the app's jobs don't disturb these."""
    import thread_manager
    m = thread_manager.ThreadManager()
    m.max_slots = lambda: 2
    yield m
    m._exiting = True


class Steps:
    """! @brief A job that counts its steps, with a checkpoint before each, until told to stop."""

    def __init__(self, tm):
        self.tm, self.n, self.stop = tm, 0, threading.Event()

    def __call__(self):
        while not self.stop.is_set():
            self.tm.checkpoint()
            self.n += 1
            time.sleep(0.005)

    def moves(self, seconds=0.2):
        time.sleep(0.05)
        before = self.n
        time.sleep(seconds)
        return self.n > before


def _queue(tm, name, jobs, handle, priority):
    tm.register_source(name, lambda: jobs.pop(0) if jobs else None, handle, priority=priority)


def test_live_job_pauses_what_is_below_it(tm):
    low, live = Steps(tm), Steps(tm)
    a = tm.start("low", low, priority=6)
    assert _wait(lambda: low.n > 3)
    b = tm.start("live", live, priority=2)
    assert _wait(lambda: live.n > 3) and not low.moves()
    assert tm.source_stats()["low"]["running_jobs"][0]["yielding"]
    live.stop.set()
    b.join(5)
    assert low.moves()
    low.stop.set()
    a.join(5)


def test_background_job_does_not_pause_a_lower_one(tm):
    low, high = Steps(tm), Steps(tm)
    threads = [tm.start("low", low, priority=9), tm.start("high", high, priority=5)]
    assert _wait(lambda: high.n > 3) and low.moves()
    low.stop.set(); high.stop.set()
    for t in threads:
        t.join(5)


def test_level_ten_runs_only_alone(tm):
    other, last = Steps(tm), Steps(tm)
    a = tm.start("other", other, priority=9)
    assert _wait(lambda: other.n > 0)
    b = tm.start("last", last, priority=10)
    time.sleep(0.2)
    assert last.n == 0 and tm.source_stats()["last"]["waiting"] == 1
    other.stop.set()
    a.join(5)
    assert _wait(lambda: last.n > 0)
    other.stop.clear()
    a = tm.start("other", other, priority=9)
    assert _wait(lambda: other.moves(0.05)) and not last.moves()
    other.stop.set(); last.stop.set()
    a.join(5); b.join(5)


def test_a_request_pauses_every_job(tm):
    live = Steps(tm)
    t = tm.start("live", live, priority=1)
    assert _wait(lambda: live.n > 0)
    with tm.foreground_request():
        assert not live.moves()
    assert live.moves()
    live.stop.set()
    t.join(5)


def test_changing_a_priority_acts_on_running_jobs(tm):
    a, b = Steps(tm), Steps(tm)
    threads = [tm.start("a", a, priority=6), tm.start("b", b, priority=6)]
    assert _wait(lambda: a.n and b.n)
    tm.set_priorities({"a": 1})
    assert a.moves() and not b.moves()
    tm.set_priorities({"b": 0})
    assert b.moves() and not a.moves()
    tm.set_priorities({})
    assert a.moves() and b.moves()
    with pytest.raises(ValueError):
        tm.set_priorities({"a": 11})
    a.stop.set(); b.stop.set()
    for t in threads:
        t.join(5)


def test_pause_stops_a_running_job_and_lets_lower_ones_on(tm):
    live, low = Steps(tm), Steps(tm)
    a = tm.start("live", live, priority=2)
    assert _wait(lambda: live.n > 0)
    assert tm.pause_source("live") and not live.moves()
    b = tm.start("low", low, priority=8)
    assert _wait(lambda: low.n > 0)
    tm.resume_source("live")
    assert live.moves() and not low.moves()
    live.stop.set()
    a.join(5)
    low.stop.set()
    b.join(5)


def test_sources_start_in_priority_order_and_equals_take_turns(tm):
    order, gate = [], threading.Event()

    def handle(j):
        gate.wait(5)
        order.append(j)
    for name, p in (("late", 8), ("first", 5), ("even_a", 6), ("even_b", 6)):
        tm._defaults[name] = p
        tm.pause_source(name)
    _queue(tm, "late", ["l"], handle, 8)
    _queue(tm, "even_a", ["a1", "a2"], handle, 6)
    _queue(tm, "even_b", ["b1", "b2"], handle, 6)
    _queue(tm, "first", ["f"], handle, 5)
    with tm._lock:
        tm._paused.clear()
    gate.set()
    tm.wake()
    assert _wait(lambda: len(order) == 6)
    assert order == ["f", "a1", "b1", "a2", "b2", "l"]


def test_live_source_starts_though_background_fills_the_pool(tm):
    low, done = Steps(tm), threading.Event()
    _queue(tm, "low", ["x"], lambda j: low(), 6)
    tm.wake()
    assert _wait(lambda: low.n > 0)
    _queue(tm, "live", ["y"], lambda j: done.set(), 3)
    tm.wake()
    assert done.wait(5)
    low.stop.set()


def test_a_waiting_call_is_not_queued_twice(tm):
    live, runs = Steps(tm), []
    t = tm.start("live", live, priority=1)
    assert _wait(lambda: live.n > 0)
    a = tm.start("scan", runs.append, 1, priority=6)
    assert tm.start("scan", runs.append, 1, priority=6) is a
    b = tm.start("scan", runs.append, 2, priority=6)
    assert b is not a
    live.stop.set()
    for x in (t, a, b):
        x.join(5)
    assert sorted(runs) == [1, 2]


def test_lock_holder_borrows_the_waiters_priority(tm):
    lk, holding, got = tm.lock(), threading.Event(), threading.Event()

    def slow():
        with lk:
            holding.set()
            for _ in tm.paced(range(20)):
                time.sleep(0.01)

    def urgent():
        with lk:
            got.set()
    a = tm.start("slow", slow, priority=7)
    assert holding.wait(5)
    b = tm.start("urgent", urgent, priority=1)
    assert got.wait(5), "the paused holder never released the lock"
    a.join(5); b.join(5)
    assert not lk.locked()


def test_a_resting_live_job_holds_nobody_back(tm):
    low = Steps(tm)
    a = tm.start("retry", tm.rest, 1.0, priority=1)
    b = tm.start("low", low, priority=8)
    assert _wait(lambda: low.n > 0, 0.8), "a sleeping retry held background work back"
    low.stop.set()
    a.join(5); b.join(5)


def test_open_transaction_is_never_paused(app):
    import thread_manager as tm
    state = {}

    def job():
        db = app._db()
        db.execute("BEGIN IMMEDIATE")
        state["in"] = True
        while not state.get("urgent"):
            time.sleep(0.01)
        tm.checkpoint()
        state["past"] = True
        db.rollback()
    live = Steps(tm)
    a = tm.start("test_txn", job, priority=6)
    assert _wait(lambda: state.get("in"))
    b = tm.start("test_live", live, priority=1)
    assert _wait(lambda: live.n > 0)
    state["urgent"] = True
    assert _wait(lambda: state.get("past"))
    live.stop.set()
    a.join(5); b.join(5)


def test_queue_works_items_off_one_at_a_time(tm):
    seen, at_once, peak = [], [0], [0]

    def handle(item):
        at_once[0] += 1
        peak[0] = max(peak[0], at_once[0])
        time.sleep(0.02)
        at_once[0] -= 1
        if item == "bad":
            raise ValueError("one bad item")
        seen.append(item)
    q = tm.queue("work", handle, priority=5)
    for i in (1, "bad", 2, 3):
        q.put(i)
    q.put("first", urgent=True)
    assert _wait(lambda: len(seen) == 4) and peak[0] == 1
    assert seen.index("first") < seen.index(3)
    assert _wait(lambda: not tm.inflight("work"))
    q.put(4)
    assert _wait(lambda: 4 in seen), "a drained queue starts again"


def test_later_runs_once_after_the_last_ask(tm):
    runs = []
    for i in range(5):
        tm.later("save", 0.3, runs.append, i)
        time.sleep(0.05)
    assert runs == [] and _wait(lambda: runs == [4])
    tm.later("save", 0.1, runs.append, 5)
    tm.cancel_later("save")
    time.sleep(0.3)
    assert runs == [4]


def test_every_repeats_when_due_and_never_overlaps(tm):
    runs, due, gate = [], [False], threading.Event()

    def work():
        runs.append(1)
        gate.wait(5)
    tm.every("sweep", 0.05, work, priority=8, due=lambda: due[0], first=0)
    time.sleep(0.2)
    assert not runs
    due[0] = True
    tm.wake()
    assert _wait(lambda: runs)
    time.sleep(0.2)
    assert len(runs) == 1
    gate.set()
    assert _wait(lambda: len(runs) > 1)


def test_helper_and_pool_threads_share_the_jobs_priority(tm):
    seen = {}

    def job():
        tm.helper("feed", lambda: seen.update(helper=tm.current_priority())).join(5)
        with tm.pool(3, io=True) as ex:
            seen["pool"] = ex.submit(tm.current_priority).result()
            seen["workers"] = ex._max_workers
    tm.start("job", job, priority=7).join(5)
    assert seen == {"helper": 7, "pool": 7, "workers": 3}


def test_a_paused_job_stops_its_child_process(tm):
    import subprocess
    import sys
    psutil = pytest.importorskip("psutil")
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    live, stop = Steps(tm), threading.Event()

    def job():
        while not stop.is_set():
            tm.checkpoint(process=p)
            time.sleep(0.01)
    try:
        a = tm.start("encode", job, priority=6)
        assert _wait(lambda: tm.inflight("encode"))
        b = tm.start("live", live, priority=2)
        state = lambda: psutil.Process(p.pid).status()
        assert _wait(lambda: state() == psutil.STATUS_STOPPED)
        live.stop.set()
        b.join(5)
        assert _wait(lambda: state() != psutil.STATUS_STOPPED)
        stop.set()
        a.join(5)
    finally:
        p.kill()


def test_a_screen_pauses_every_job_for_a_moment(tm):
    live, now, done = Steps(tm), Steps(tm), []
    tm.start("live", live, priority=1)
    assert _wait(lambda: live.n > 3)
    tm.hold(0, 0.8)
    tm.start("late", lambda: done.append(1), priority=1)
    tm.start("now", now, priority=0)
    assert not live.moves(0.2) and now.n > 3 and not done
    now.stop.set()
    assert _wait(lambda: done) and live.moves()
    live.stop.set()


def test_a_video_goes_before_uploads_but_not_music_before_them(tm):
    up = Steps(tm)
    tm.start("up", up, priority=2)
    assert _wait(lambda: up.n > 3)
    tm.hold(2, 5)
    assert up.moves() and tm.would_wait("bulk", 4) and not tm.would_wait("more", 2)
    tm.hold(1, 0.5)
    assert not up.moves(0.2)
    assert _wait(lambda: up.moves(0.1))
    up.stop.set()


def test_a_task_somebody_waits_for_starts_after_its_limit(tm):
    tm.hold(0, 30)
    began = time.monotonic()
    with tm.task("upload", priority=2, at_most=0.3):
        assert 0.25 < time.monotonic() - began < 3


def test_a_background_job_with_a_limit_starts_beside_a_live_one(tm):
    live, ran, held = Steps(tm), threading.Event(), threading.Event()
    tm.start("moving", live, priority=2)
    assert _wait(lambda: live.n > 3)
    tm.start("measure", ran.set, priority=5, at_most=0.3)
    assert not ran.wait(0.1) and ran.wait(3) and live.moves()
    tm.pause_source("measure")
    tm.start("measure", held.set, priority=5, at_most=0.1)
    assert not held.wait(0.6), "an admin's pause has no limit"
    tm.resume_source("measure")
    live.stop.set()
    assert held.wait(5)


def test_a_schedules_priority_follows_its_function(tm):
    level = [9]
    job = Steps(tm)
    tm.every("tiers", 0.2, job, priority=lambda: level[0], first=0)
    assert _wait(lambda: job.n > 2)
    level[0] = 1
    assert _wait(lambda: tm.priority("tiers") == 1)
    tm.cancel_later("tiers")
    job.stop.set()