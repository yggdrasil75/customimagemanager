"""! @file
@brief The write queue (db_gate.py): writers of this process take turns and never meet at
SQLite's lock, reads are never held up, and a burst of writers loses no write."""
import sqlite3
import threading
import time

import pytest

import db_gate


@pytest.fixture
def db(tmp_path):
    """! @brief open(gated=True) -> a new WAL connection to one file with table t."""
    path = str(tmp_path / "g.db")
    gate = db_gate.WriteGate(stuck_seconds=5.0)
    conns = []

    def open_(gated=True, busy_ms=0):
        c = sqlite3.connect(path, factory=db_gate.Connection, isolation_level="IMMEDIATE",
                            check_same_thread=False, timeout=busy_ms / 1000)
        c.execute("PRAGMA journal_mode=WAL")
        c.gate = gate if gated else None
        conns.append(c)
        return c
    c = open_()
    c.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v)")
    c.commit()
    open_.gate = gate
    yield open_
    for c in conns:
        c.close()


@pytest.mark.parametrize("sql,write", [
    ("SELECT 1", False), ("-- note\n  update t set v=1", True), ("/* x */ INSERT INTO t VALUES (1,2)", True),
    ("BEGIN", False), ("BEGIN IMMEDIATE", True), ("WITH a AS (SELECT 1) SELECT * FROM a", False),
    ("WITH a AS (SELECT 1) DELETE FROM t", True), ("PRAGMA data_version", False), ("SAVEPOINT s", False)])
def test_is_write(sql, write):
    assert db_gate.is_write(sql) is write


@pytest.mark.parametrize("how", ["execute", "executemany", "executescript", "cursor", "with"])
def test_every_way_to_write_takes_the_turn_and_gives_it_back(db, how):
    c = db()
    n = db.gate.stats["writes"]
    if how == "execute":
        c.execute("INSERT INTO t VALUES (1, 1)")
        assert db.gate._holder[0] is c
        c.commit()
    elif how == "executemany":
        c.executemany("INSERT INTO t VALUES (?, 1)", [(1,), (2,)])
        c.commit()
    elif how == "executescript":
        c.executescript("INSERT INTO t VALUES (1, 1); INSERT INTO t VALUES (2, 1);")
    elif how == "cursor":
        c.cursor().execute("INSERT INTO t VALUES (1, 1)")
        c.rollback()
    else:
        with pytest.raises(ZeroDivisionError):
            with c:
                c.execute("INSERT INTO t VALUES (1, 1)")
                1 / 0
    assert db.gate.stats["writes"] == n + 1 and db.gate._holder is None and not c.in_transaction


def test_many_writers_lose_nothing_and_never_see_a_locked_database(db):
    """! 12 threads, no busy timeout at all: without the queue almost every write fails."""
    def run(gated):
        errors = []

        def work():
            c = db(gated)
            for _ in range(25):
                try:
                    v = c.execute("SELECT COUNT(*) FROM t").fetchone()[0]
                    c.execute("INSERT INTO t (v) VALUES (?)", (v,))
                    time.sleep(0.0005)
                    c.commit()
                except sqlite3.OperationalError as e:
                    errors.append(str(e))
                    c.rollback()
        ts = [threading.Thread(target=work) for _ in range(12)]
        [t.start() for t in ts], [t.join() for t in ts]
        return errors
    before = db().execute("SELECT COUNT(*) FROM t").fetchone()[0]
    assert run(True) == []
    assert db().execute("SELECT COUNT(*) FROM t").fetchone()[0] == before + 300
    assert any("locked" in e for e in run(False)), "the queue is what prevents it"


def test_reads_do_not_wait_for_a_writer(db):
    w, r = db(), db()
    w.execute("INSERT INTO t VALUES (1, 'new')")
    t0, box = time.monotonic(), []
    th = threading.Thread(target=lambda: box.append(r.execute("SELECT COUNT(*) FROM t").fetchone()[0]))
    th.start()
    th.join(2)
    assert box == [0] and time.monotonic() - t0 < 1.0 and db.gate.stats["waited"] == 0
    w.commit()


def test_a_transaction_that_read_first_can_still_write(db):
    """! A deferred one fails at once ("database is locked", whatever the timeout) when
    another connection commits between its read and its write."""
    a, b = db(), db()
    cur = a.execute("SELECT * FROM t")
    cur.fetchall()
    b.execute("INSERT INTO t VALUES (1, 1)")
    b.commit()
    a.execute("INSERT INTO t VALUES (2, 2)")
    a.commit()
    assert a.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 2


def test_urgent_writers_go_first_and_nobody_starves(db):
    prio, order = threading.local(), []
    db.gate._priority = lambda: getattr(prio, "v", 0)
    holder = db()
    holder.execute("INSERT INTO t VALUES (1, 1)")

    def work(name, p):
        prio.v = p
        c = db()
        c.execute("INSERT INTO t (v) VALUES (?)", (name,))
        order.append(name)
        c.commit()
    ts = []
    for name, p in (("background", 9), ("batch", 3), ("request", 0)):
        ts.append(threading.Thread(target=work, args=(name, p)))
        ts[-1].start()
        time.sleep(0.05)
    holder.commit()
    [t.join(5) for t in ts]
    assert order == ["request", "batch", "background"]
    assert 9 * db_gate.PRIORITY_SECONDS < 30, "the longest a background write is put off"


def test_only_a_stuck_holder_fails_a_waiter(db):
    db.gate._stuck = 0.5
    a, b = db(), db()
    a.execute("INSERT INTO t VALUES (1, 1)")
    err = []

    def work():
        try:
            b.execute("INSERT INTO t VALUES (2, 2)")
        except sqlite3.OperationalError as e:
            err.append(str(e))
    t = threading.Thread(target=work)
    t.start()
    t.join(5)
    assert err and "database is locked" in err[0] and "INSERT INTO t VALUES (1, 1)" in err[0]
    a.commit()
    b.execute("INSERT INTO t VALUES (2, 2)")
    b.commit()


def test_same_thread_on_two_connections_is_told_at_once(db):
    a, b = db(), db()
    a.execute("INSERT INTO t VALUES (1, 1)")
    t0 = time.monotonic()
    with pytest.raises(sqlite3.OperationalError, match="this thread"):
        b.execute("INSERT INTO t VALUES (2, 2)")
    assert time.monotonic() - t0 < 1
    a.rollback()


def test_closing_a_writing_connection_frees_the_queue(db):
    a, b = db(), db()
    a.execute("INSERT INTO t VALUES (1, 1)")
    a.close()
    b.execute("INSERT INTO t VALUES (1, 1)")
    b.commit()


def test_the_library_uses_the_queue(app):
    d = app._db()
    d.commit()
    gate = app._write_gate(app.os.path.abspath(app.DB_PATH))
    assert d.gate is gate and d.isolation_level == "IMMEDIATE"
    n = gate.stats["writes"]
    d.execute("CREATE TABLE IF NOT EXISTS _gate_t (x)")
    d.execute("INSERT INTO _gate_t VALUES (1)")
    assert gate._holder[0] is d
    d.execute("DROP TABLE _gate_t")
    d.commit()
    assert gate._holder is None and gate.stats["writes"] >= n + 2
    assert app._db_stats()["write"]["writes"] == gate.stats["writes"]


@pytest.mark.parametrize("table,sql", [
    ("favorites", "DELETE FROM favorites WHERE rel_path='a'"),
    ("album_activity", "DELETE FROM album_activity WHERE rel_path='a'"),
    ("training_set_members", "DELETE FROM training_set_members WHERE rel_path='a'"),
    ("auth_sessions", "DELETE FROM auth_sessions WHERE user_id=1"),
    ("fs_outbox", "DELETE FROM fs_outbox WHERE peer_id=1"),
    ("trash_items", "SELECT 1 FROM trash_items WHERE rel_path='a'"),
    ("music_plays", "DELETE FROM music_plays WHERE played_at<1"),
    ("files", "UPDATE files SET comic_folder='a' WHERE rel_path > 'a/' AND rel_path < 'a0'")])
def test_frequent_writes_find_their_rows_by_index(app, table, sql):
    """! @brief A write that scans its table keeps every other writer waiting meanwhile."""
    with app.app.app_context():
        db = app._db()
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            pytest.skip(f"no {table} table (module off)")
        plan = " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql))
    assert "SEARCH" in plan and "SCAN" not in plan, plan


def test_comic_pages_are_the_files_directly_in_the_folder(app):
    from modules.comics import comics_core
    with app.app.app_context():
        db = app._db()
        for rel in ("c_x/1.jpg", "c_x/sub/2.jpg", "c_x2/3.jpg", "c%x/4.jpg"):
            db.execute("INSERT OR REPLACE INTO files(rel_path) VALUES (?)", (rel,))
        db.commit()
        try:
            comics_core._set_comic_membership("c_x")
            got = [r[0] for r in db.execute("SELECT rel_path FROM files WHERE comic_folder='c_x'")]
        finally:
            db.execute("DELETE FROM files WHERE rel_path LIKE 'c_x%' OR rel_path LIKE 'c%x/%'")
            db.commit()
    assert got == ["c_x/1.jpg"]
