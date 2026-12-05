"""! @file
@brief A background job never leaves its thread's transaction open: the pool's threads
are reused, and a transaction a job left open (after one of its writes timed out on the
lock and the error was swallowed) used to hold the write lock into every later job on
that thread - minutes, while every other writer waited out busy_timeout and failed."""
import threading
import time

import pytest


def _run_job(app, handle, timeout=20):
    """! @brief Run `handle` as one background job (its own source); wait for it to end."""
    import thread_manager
    done, box = threading.Event(), {"job": True}
    name = f"test-job-{time.monotonic_ns()}"

    def claim():
        j, box["job"] = box["job"], None
        return j

    def run(_job):
        try:
            handle()
        finally:
            done.set()
    thread_manager.register_source(name, claim, run)
    thread_manager.wake()
    assert done.wait(timeout), "the background job never ran"
    time.sleep(0.3)                       # the job-end hooks run right after handle returns


@pytest.fixture
def scratch(app):
    db = app._db()
    db.execute("CREATE TABLE IF NOT EXISTS _job_tx_test (k TEXT PRIMARY KEY)")
    db.execute("DELETE FROM _job_tx_test")
    db.commit()
    yield
    db.execute("DROP TABLE IF EXISTS _job_tx_test")
    db.commit()


def _keys(app):
    return {r[0] for r in app._db().execute("SELECT k FROM _job_tx_test")}


def test_finished_job_commits_what_it_left_open(app, scratch):
    state = {}

    def handle():
        app._db().execute("INSERT INTO _job_tx_test VALUES ('kept')")    # never committed
        state["conn"] = app._db()
    _run_job(app, handle)
    assert not state["conn"].in_transaction
    assert "kept" in _keys(app)


def test_failed_job_is_rolled_back(app, scratch):
    state = {}

    def handle():
        app._db().execute("INSERT INTO _job_tx_test VALUES ('half')")
        state["conn"] = app._db()
        raise RuntimeError("database is locked")
    _run_job(app, handle)
    assert not state["conn"].in_transaction
    assert "half" not in _keys(app)