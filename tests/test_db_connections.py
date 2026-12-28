"""! @file
@brief The SQLite connection limit: jobs and requests give connections back when many are
open, a thread waits for a free one, and nothing waits for good."""
import threading
import time

import pytest


@pytest.fixture
def limit(app, monkeypatch):
    """! @brief set(n): allow n connections more than are open now."""
    app._db()

    def set_(extra):
        with app._all_conns_lock:
            n = len(app._all_conns) + extra
        monkeypatch.setitem(app.state, "db_max_connections", n)
        return n
    return set_


def _hold(app, release, opened):
    app._db().execute("SELECT 1")
    opened.release()
    release.wait(10)
    app._db_close()


def test_a_thread_waits_for_a_free_connection(app, limit, monkeypatch):
    monkeypatch.setattr(app, "DB_WAIT_SECONDS", 5.0)
    n = limit(1)
    release, opened = threading.Event(), threading.Semaphore(0)
    a = threading.Thread(target=_hold, args=(app, release, opened))
    a.start()
    assert opened.acquire(timeout=5)
    b = threading.Thread(target=_hold, args=(app, release, opened))
    b.start()
    assert not opened.acquire(timeout=0.3)
    assert app._db_stats()["waiting"] == 1 and app._db_stats()["open"] == n
    release.set()
    assert opened.acquire(timeout=5)
    a.join(5); b.join(5)


def test_the_wait_ends(app, limit, monkeypatch):
    monkeypatch.setattr(app, "DB_WAIT_SECONDS", 0.2)
    limit(0)
    over = app._db_stats()["over"]
    release, opened = threading.Event(), threading.Semaphore(0)
    t = threading.Thread(target=_hold, args=(app, release, opened))
    t.start()
    assert opened.acquire(timeout=5), "a thread was refused a connection for good"
    assert app._db_stats()["over"] == over + 1
    release.set()
    t.join(5)


def test_release_only_when_crowded(app, monkeypatch):
    conn = app._db()
    monkeypatch.setitem(app.state, "db_max_connections", 4000)
    app._db_release()
    assert app._db() is conn
    monkeypatch.setitem(app.state, "db_max_connections", 1)
    app._db_release()
    assert app._db() is not conn


def test_a_started_job_leaves_no_connection(app):
    import thread_manager
    seen = {}

    def job():
        seen["conn"] = app._db()
        app._thumbdb()
        seen["thread"] = threading.current_thread()
    thread_manager.start("test_conn", job).join(5)
    time.sleep(0.05)
    with app._all_conns_lock:
        assert not [t for _c, t in app._all_conns.values() if t is seen["thread"]]


def test_auto_limit_fits_the_threads(app, monkeypatch):
    monkeypatch.setitem(app.state, "db_max_connections", 0)
    assert 16 <= app._db_limit() <= 4096
