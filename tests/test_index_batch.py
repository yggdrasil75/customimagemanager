"""! @file
@brief Bulk indexing (startup walk, sync pull): files are read and decoded on the
pool, then written by one thread in ONE transaction - one write lock, one commit -
instead of several commits per file from every worker. A file whose write fails is
undone alone; "file.indexed" goes out after the commit."""
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
import db_gate

import pytest
from PIL import Image


@pytest.fixture
def pngs(app):
    d = os.path.join(app.MEDIA_DIR, "batch_idx")
    os.makedirs(d, exist_ok=True)
    rels = []
    for i in range(6):
        Image.new("RGB", (40, 30), (40 * i, 80, 120)).save(os.path.join(d, f"p{i}.png"))
        rels.append(f"batch_idx/p{i}.png")
    yield rels
    db = app._db()
    db.execute("DELETE FROM files WHERE rel_path LIKE 'batch_idx/%'")
    db.commit()
    shutil.rmtree(d, ignore_errors=True)


def _rows(app, rels):
    q = ",".join("?" * len(rels))
    return {r["rel_path"]: r for r in app._db().execute(
        f"SELECT rel_path, width, height, sha256 FROM files WHERE rel_path IN ({q})", rels)}


def test_batch_writes_every_file_in_one_commit(app, host, pngs, monkeypatch):
    # real commits on this thread's library connection before the modules hear of
    # the files (their handlers then write on their own; the thumbnail cache is
    # another database)
    seen, commits = [], []
    main, real = app._db(), db_gate.Connection.commit

    def commit(self):
        if self is main and not seen and not self._batch:
            commits.append(1)
        real(self)
    monkeypatch.setattr(db_gate.Connection, "commit", commit)
    # first in line, so `seen` is set before any module's handler commits
    hook = lambda rel_path, abs_path=None, **_: seen.append((rel_path, rel_path in _rows(app, [rel_path])))
    host.event_hooks.setdefault("file.indexed", []).insert(0, hook)
    try:
        with ThreadPoolExecutor(4) as ex:
            ok = app._index_files(ex, pngs, force=True)
    finally:
        host.event_hooks["file.indexed"].remove(hook)
    assert ok == [True] * len(pngs)
    rows = _rows(app, pngs)
    assert set(rows) == set(pngs) and all(r["width"] == 40 and r["sha256"] for r in rows.values())
    # the writers' own commits were held back: one real commit for the whole batch
    assert len(commits) == 1, commits
    # announced after the commit, so a module reading the row finds it
    assert sorted(seen) == sorted((r, True) for r in pngs)


def test_one_failing_file_does_not_undo_the_batch(app, pngs, monkeypatch):
    real = app._upsert_file

    def upsert(rel_path, *a, **kw):
        real(rel_path, *a, **kw)                 # written, then fails: must be undone
        if rel_path.endswith("p2.png"):
            raise RuntimeError("boom")
    monkeypatch.setattr(app, "_upsert_file", upsert)
    with ThreadPoolExecutor(4) as ex:
        ok = app._index_files(ex, pngs, force=True)
    assert ok == [r != "batch_idx/p2.png" for r in pngs]
    assert set(_rows(app, pngs)) == set(pngs) - {"batch_idx/p2.png"}
    assert not app._db().in_transaction


def test_unchanged_files_write_nothing(app, pngs):
    with ThreadPoolExecutor(4) as ex:
        assert all(app._index_files(ex, pngs, force=True))
        assert app._index_files(ex, pngs) == [False] * len(pngs)