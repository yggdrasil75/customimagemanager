"""! @file
@brief The write queue in front of a SQLite file. SQLite has one write lock per file (no
row or page locks, whatever the indexes): connections that write at the same time collide,
poll for the lock, and fail with "database is locked". Here a connection takes its turn
before its first write and keeps it until it commits, so writers of this process never
meet at SQLite's lock. Reads never touch the queue: in WAL mode they neither wait for a
writer nor hold one up."""
import heapq
import itertools
import re
import sqlite3
import threading
import time

## @brief Seconds of waiting one priority step is worth: urgent writes go first, none starves.
PRIORITY_SECONDS = 0.5
## @brief A write lock held this long is reported (and counted) as slow.
SLOW_HOLD_SECONDS = 1.0

_LEADING = re.compile(r"(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.S)
_WRITES = frozenset({"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER", "REINDEX", "ANALYZE", "VACUUM"})
_WRITE_IN_CTE = re.compile(r"\b(?:INSERT|UPDATE|DELETE|REPLACE)\b", re.I)


def is_write(sql):
    """! @brief True for a statement that takes the write lock."""
    start = _LEADING.match(sql).end()
    word = re.match(r"\w*", sql[start:start + 12]).group().upper()
    if word == "BEGIN":
        return bool(re.match(r"BEGIN\s+(IMMEDIATE|EXCLUSIVE)", sql[start:], re.I))
    return word in _WRITES or (word == "WITH" and bool(_WRITE_IN_CTE.search(sql)))


class WriteGate:
    """! @brief The queue of one database file.
    @property stats  {writes, waited, longest_wait, longest_hold, slow, slowest}."""

    def __init__(self, stuck_seconds=30.0, priority=None, on_slow=None):
        """! @brief A free gate.
        @param stuck_seconds  a waiter gives up only when one holder kept the lock this long.
        @param priority       fn() -> the calling thread's priority, 0 the most urgent.
        @param on_slow        fn(seconds, thread name, sql) after a hold of SLOW_HOLD_SECONDS."""
        self._cond = threading.Condition()
        self._queue = []
        self._order = itertools.count()
        self._holder = None
        self._since = 0.0
        self._stuck = stuck_seconds
        self._priority = priority or (lambda: 0)
        self._on_slow = on_slow
        self.stats = {"writes": 0, "waited": 0, "longest_wait": 0.0, "longest_hold": 0.0, "slow": 0,
                      "slowest": ""}

    def acquire(self, owner, sql=""):
        """! @brief Wait for `owner`'s turn to write.
        @throws sqlite3.OperationalError when the holder is stuck, or is this very thread."""
        me, now = threading.current_thread(), time.monotonic()
        ticket = (now + self._priority() * PRIORITY_SECONDS, next(self._order))
        with self._cond:
            heapq.heappush(self._queue, ticket)
            try:
                while self._holder is not None or self._queue[0] != ticket:
                    if self._holder is not None and self._holder[1] is me:
                        raise sqlite3.OperationalError("database is locked: this thread writes on another connection")
                    left = self._stuck if self._holder is None else self._since + self._stuck - time.monotonic()
                    if left <= 0:
                        raise sqlite3.OperationalError(
                            f"database is locked: {self._holder[1].name} has been writing for "
                            f"{time.monotonic() - self._since:.0f}s ({self._holder[2]})")
                    self._cond.wait(min(left, 1.0))
            except BaseException:
                self._queue.remove(ticket)
                heapq.heapify(self._queue)
                self._cond.notify_all()
                raise
            heapq.heappop(self._queue)
            self._holder = (owner, me, " ".join(sql.split())[:160])
            self._since = time.monotonic()
            waited = self._since - now
            self.stats["writes"] += 1
            self.stats["waited"] += waited > 0.001
            self.stats["longest_wait"] = max(self.stats["longest_wait"], waited)

    def release(self, owner):
        """! @brief End `owner`'s turn (nothing when it has none)."""
        with self._cond:
            if self._holder is None or self._holder[0] is not owner:
                return
            _owner, thread, sql = self._holder
            held = time.monotonic() - self._since
            self._holder = None
            if held > self.stats["longest_hold"]:
                self.stats.update(longest_hold=held, slowest=f"{thread.name}: {sql}")
            self.stats["slow"] += held >= SLOW_HOLD_SECONDS
            self._cond.notify_all()
        if held >= SLOW_HOLD_SECONDS and self._on_slow is not None:
            self._on_slow(held, thread.name, sql)

    def snapshot(self):
        """! @brief The counters, how many wait and how long the current holder has written."""
        with self._cond:
            return {**self.stats, "waiting": len(self._queue),
                    "held": time.monotonic() - self._since if self._holder else 0.0}


class _Cursor(sqlite3.Cursor):
    """! @brief A cursor whose writes go through its connection's gate."""

    def execute(self, sql, *args):
        self.connection._before(sql)
        try:
            return super().execute(sql, *args)
        finally:
            self.connection._after()

    def executemany(self, sql, *args):
        self.connection._before(sql)
        try:
            return super().executemany(sql, *args)
        finally:
            self.connection._after()

    def executescript(self, sql):
        self.connection._before(sql, script=True)
        try:
            return super().executescript(sql)
        finally:
            self.connection._after()


class Connection(sqlite3.Connection):
    """! @brief A connection that queues for the write lock (`gate`, None: it does not) before
    its first write and opens its write transactions with BEGIN IMMEDIATE, so a transaction
    that read first can't fail halfway because someone else committed meanwhile.
    Inside a batch a commit() is held back and a rollback() undoes the current savepoint."""
    gate = None
    _writing = False
    _batch = False
    _sp = None

    def cursor(self, factory=_Cursor):
        return super().cursor(factory)

    def execute(self, sql, *args):
        """! @brief As sqlite3's, through this class's cursor (the C method skips it)."""
        return self.cursor().execute(sql, *args)

    def executemany(self, sql, *args):
        return self.cursor().executemany(sql, *args)

    def executescript(self, sql):
        return self.cursor().executescript(sql)

    def _before(self, sql, script=False):
        if self.gate is not None and not self._writing and (script or is_write(sql)):
            self.gate.acquire(self, sql)
            self._writing = True

    def _after(self):
        if self._writing and not self.in_transaction:
            self._writing = False
            self.gate.release(self)

    def commit(self):
        if self._batch:
            return
        try:
            super().commit()
        finally:
            self._after()

    def rollback(self):
        if self._batch and self._sp:
            self.execute(f"ROLLBACK TO {self._sp}")
            return
        try:
            super().rollback()
        finally:
            self._after()

    def close(self):
        try:
            super().close()
        finally:
            if self._writing:
                self._writing = False
                self.gate.release(self)

    def __exit__(self, exc_type, exc, tb):
        self.commit() if exc_type is None else self.rollback()
        return False
