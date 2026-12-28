"""! @file
@brief Persistent training-image selection.

A "selection set" is a named, persistent bag of rel_paths the user is curating
for a training run. It survives restarts (stored in library.db) so a 5000-image
pick made today is still there next week without keeping anything open.

Selection strategies (pick N images from the library, minus what's already kept):
  - recent   : semi-random over the most recent N*2 files (by files.mtime)
  - random   : uniform random over the whole library
  - diverse  : greedy farthest-point over whole-image embeddings, so the picked
               set spreads across embedding space (most distinct look/content)

Running a selection creates a fresh numbered set ("Set 1", "Set 2", ...) and
stores the picks into it immediately - there is no separate "keep" step. You
can optionally exclude images that already live in any other set so the same
image isn't pulled into two sets. "clear" empties a set; "delete" removes it.
Neither ever touches the gallery/library.
"""

import time
import json
import random
import numpy as np



# -- schema --------------------------------------------------------------------
def ensure_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS training_sets(
        name     TEXT PRIMARY KEY,
        created  REAL,
        updated  REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS training_set_members(
        set_name TEXT NOT NULL,
        rel_path TEXT NOT NULL,
        added    REAL,
        PRIMARY KEY(set_name, rel_path))""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tsm_set ON training_set_members(set_name)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_tsm_file ON training_set_members(rel_path)")
    db.execute("""CREATE TABLE IF NOT EXISTS training_set_meta(
        set_name TEXT PRIMARY KEY,
        weights  TEXT,
        accuracy REAL,
        updated  REAL)""")
    # -- migrations ----------------------------------------------------------
    # A set now keeps an isolated WORKING COPY of each image under
    # media/.training_sets/<set>/input/, so editing/adding/removing boxes for
    # training never touches the gallery original. Members therefore carry:
    #   rel_path  -- the gallery source (kept for provenance / re-copy)
    #   work_path -- the editable copy the trainer/editor actually operates on
    #   checked   -- whether the user has opened/reviewed this image yet
    mcols = {r[1] for r in db.execute("PRAGMA table_info(training_set_members)")}
    if "work_path" not in mcols:
        db.execute("ALTER TABLE training_set_members ADD COLUMN work_path TEXT")
    if "checked" not in mcols:
        db.execute("ALTER TABLE training_set_members ADD COLUMN checked INTEGER DEFAULT 0")
    # gallery_safe: when 1, the set only ADDS boxes (nothing the gallery would
    # miss); when 0, the workflow may remove/replace boxes, so edits are kept in
    # the isolated copy and never mirrored back. Purely advisory + gates mirror.
    scols = {r[1] for r in db.execute("PRAGMA table_info(training_set_meta)")}
    if "gallery_safe" not in scols:
        db.execute("ALTER TABLE training_set_meta ADD COLUMN gallery_safe INTEGER DEFAULT 0")
    # Training-config PRESETS: named snapshots of the trainer's settings fields,
    # global (not tied to a set). `settings` is a JSON blob of field->value.
    db.execute("""CREATE TABLE IF NOT EXISTS training_presets(
        name     TEXT PRIMARY KEY,
        settings TEXT NOT NULL,
        created  REAL,
        updated  REAL)""")
    db.commit()


def set_meta(db, name, **fields):
    """! @brief Upsert per-set metadata (weights path, last accuracy, gallery_safe). Only
    provided fields are changed."""
    ensure_tables(db)
    row = db.execute("SELECT weights, accuracy, gallery_safe FROM training_set_meta "
                     "WHERE set_name=?", (name,)).fetchone()
    weights = fields.get("weights", row["weights"] if row else None)
    accuracy = fields.get("accuracy", row["accuracy"] if row else None)
    gsafe = fields.get("gallery_safe", (row["gallery_safe"] if row else 0))
    gsafe = 1 if gsafe else 0
    db.execute("INSERT INTO training_set_meta(set_name, weights, accuracy, gallery_safe, updated) "
               "VALUES(?,?,?,?,?) ON CONFLICT(set_name) DO UPDATE SET "
               "weights=excluded.weights, accuracy=excluded.accuracy, "
               "gallery_safe=excluded.gallery_safe, updated=excluded.updated",
               (name, weights, accuracy, gsafe, time.time()))
    db.commit()


def get_meta(db, name):
    ensure_tables(db)
    row = db.execute("SELECT weights, accuracy, gallery_safe, updated FROM training_set_meta "
                     "WHERE set_name=?", (name,)).fetchone()
    if not row:
        return {"weights": None, "accuracy": None, "gallery_safe": False, "updated": None}
    return {"weights": row["weights"], "accuracy": row["accuracy"],
            "gallery_safe": bool(row["gallery_safe"]), "updated": row["updated"]}


# -- training-config presets ---------------------------------------------------
# A preset is a named snapshot of the trainer's settings fields. `settings` is a
# dict of field-id -> value; a partial preset lists only what differs from the
# UI defaults (the client fills the rest in). Presets are global, not per-set.
DEFAULT_PRESETS = {
    "Default": {},
    "Fast (quick test)": {
        "tr_base_model": "yolo11n.pt", "tr_epochs": 30, "tr_batch": 8,
        "tr_imgsz": 512, "tr_patience": 20, "tr_close_mosaic": 5,
    },
    "Quality (slow)": {
        "tr_base_model": "yolo11m.pt", "tr_epochs": 300, "tr_batch": 4,
        "tr_imgsz": 640, "tr_patience": 100, "tr_optimizer": "AdamW", "tr_lr0": 0.001,
    },
    "Heavy augmentation": {
        "tr_epochs": 200, "tr_n_aug": 4,
        "tr_aug_rotate_p": 0.3, "tr_aug_rotate": 10,
        "tr_aug_scale_p": 0.5, "tr_aug_scale": 0.3,
        "tr_aug_translate_p": 0.3, "tr_aug_translate": 0.2,
        "tr_aug_shear_p": 0.15, "tr_aug_shear": 8,
        "tr_aug_fliplr_p": 0.5, "tr_aug_flipud_p": 0.1,
        "tr_aug_hsv_h_p": 0.3, "tr_aug_hsv_h": 0.02,
        "tr_aug_hsv_s_p": 0.5, "tr_aug_hsv_s": 0.5,
        "tr_aug_hsv_v_p": 0.5, "tr_aug_hsv_v": 0.4,
    },
}


def _seed_default_presets(db):
    """! @brief Insert the shipped default presets once, if the table is empty."""
    n = db.execute("SELECT COUNT(*) AS c FROM training_presets").fetchone()["c"]
    if n:
        return
    now = time.time()
    for name, settings in DEFAULT_PRESETS.items():
        db.execute("INSERT OR IGNORE INTO training_presets(name, settings, created, updated) "
                   "VALUES(?,?,?,?)", (name, json.dumps(settings), now, now))
    db.commit()


def list_presets(db):
    """! @brief All presets, oldest-created first so the defaults stay in a stable order."""
    ensure_tables(db)
    _seed_default_presets(db)
    rows = db.execute("SELECT name, settings, updated FROM training_presets "
                      "ORDER BY created ASC, name ASC").fetchall()
    out = []
    for r in rows:
        try:
            settings = json.loads(r["settings"])
        except Exception:
            settings = {}
        out.append({"name": r["name"], "settings": settings, "updated": r["updated"]})
    return out


def save_preset(db, name, settings):
    """! @brief Create or overwrite a preset. `settings` must be a dict."""
    ensure_tables(db)
    name = (name or "").strip()
    if not name:
        raise ValueError("preset name required")
    if not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    now = time.time()
    db.execute("INSERT INTO training_presets(name, settings, created, updated) "
               "VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
               "settings=excluded.settings, updated=excluded.updated",
               (name, json.dumps(settings), now, now))
    db.commit()


def delete_preset(db, name):
    ensure_tables(db)
    db.execute("DELETE FROM training_presets WHERE name=?", ((name or "").strip(),))
    db.commit()


# -- set management ------------------------------------------------------------
def list_sets(db):
    ensure_tables(db)
    rows = db.execute(
        "SELECT s.name, s.updated, "
        "(SELECT COUNT(*) FROM training_set_members m WHERE m.set_name=s.name) AS n "
        "FROM training_sets s ORDER BY s.updated DESC").fetchall()
    return [{"name": r["name"], "count": r["n"], "updated": r["updated"]} for r in rows]


def create_set(db, name):
    ensure_tables(db)
    now = time.time()
    db.execute("INSERT OR IGNORE INTO training_sets(name, created, updated) VALUES(?,?,?)",
               (name, now, now))
    db.commit()


def rename_set(db, old, new):
    """! @brief Rename a set's DB rows (members keep their rows; caller moves files
    and rewrites work_path). Raises ValueError if `new` is taken."""
    ensure_tables(db)
    if db.execute("SELECT 1 FROM training_sets WHERE name=?", (new,)).fetchone():
        raise ValueError(f"a set named {new!r} already exists")
    db.execute("UPDATE training_sets SET name=?, updated=? WHERE name=?", (new, time.time(), old))
    db.execute("UPDATE training_set_members SET set_name=? WHERE set_name=?", (new, old))
    db.execute("UPDATE training_set_meta SET set_name=? WHERE set_name=?", (new, old))
    db.commit()


def set_exists(db, name):
    ensure_tables(db)
    return bool(db.execute("SELECT 1 FROM training_sets WHERE name=?", (name,)).fetchone())


def delete_set(db, name):
    ensure_tables(db)
    db.execute("DELETE FROM training_set_members WHERE set_name=?", (name,))
    db.execute("DELETE FROM training_sets WHERE name=?", (name,))
    db.commit()


def members(db, name):
    ensure_tables(db)
    rows = db.execute(
        "SELECT rel_path FROM training_set_members WHERE set_name=? ORDER BY added",
        (name,)).fetchall()
    return [r["rel_path"] for r in rows]


def member_records(db, name):
    """! @brief Full per-member rows: source rel_path, editable work_path, checked flag."""
    ensure_tables(db)
    rows = db.execute(
        "SELECT rel_path, work_path, COALESCE(checked,0) AS checked "
        "FROM training_set_members WHERE set_name=? ORDER BY added", (name,)).fetchall()
    return [{"rel_path": r["rel_path"], "work_path": r["work_path"],
             "checked": bool(r["checked"])} for r in rows]


def work_paths(db, name):
    """! @brief The editable copies for this set (falling back to source if a copy is
    somehow missing), for training/validation to operate on."""
    return [(r["work_path"] or r["rel_path"]) for r in member_records(db, name)]


def set_checked(db, name, rel_path, checked=True):
    ensure_tables(db)
    db.execute("UPDATE training_set_members SET checked=? WHERE set_name=? AND rel_path=?",
               (1 if checked else 0, name, rel_path))
    db.commit()


def member_set(db, name):
    return set(members(db, name))


def all_member_set(db):
    """! @brief Union of rel_paths across every set - for 'exclude images already in a
    set' so the same image isn't pulled into two different sets."""
    ensure_tables(db)
    rows = db.execute("SELECT DISTINCT rel_path FROM training_set_members").fetchall()
    return {r["rel_path"] for r in rows}


def next_set_name(db):
    """! @brief Next free numbered name: 'Set 1', 'Set 2', ... Reuses the lowest gap so
    deleting Set 2 then creating again gives 'Set 2' back."""
    ensure_tables(db)
    used = set()
    for r in db.execute("SELECT name FROM training_sets").fetchall():
        nm = r["name"]
        if nm.startswith("Set "):
            try:
                used.add(int(nm[4:]))
            except ValueError:
                pass
    i = 1
    while i in used:
        i += 1
    return f"Set {i}"


def keep(db, name, rel_paths, work_paths_map=None):
    """! @brief Add rel_paths to the persistent set. When work_paths_map is given
    (rel_path -> work_path), store the editable-copy path alongside each source.
    Returns new member count."""
    ensure_tables(db)
    create_set(db, name)
    now = time.time()
    wm = work_paths_map or {}
    db.executemany(
        "INSERT OR IGNORE INTO training_set_members(set_name, rel_path, added, work_path) "
        "VALUES(?,?,?,?)",
        [(name, rp, now, wm.get(rp)) for rp in rel_paths])
    # Backfill work_path for rows added before a copy existed.
    for rp, wp in wm.items():
        db.execute("UPDATE training_set_members SET work_path=? "
                   "WHERE set_name=? AND rel_path=? AND (work_path IS NULL OR work_path='')",
                   (wp, name, rp))
    db.execute("UPDATE training_sets SET updated=? WHERE name=?", (now, name))
    db.commit()
    return db.execute("SELECT COUNT(*) FROM training_set_members WHERE set_name=?",
                      (name,)).fetchone()[0]


def clear(db, name):
    """! @brief Empty the SELECTION (persistent set). Does NOT touch files/gallery."""
    ensure_tables(db)
    db.execute("DELETE FROM training_set_members WHERE set_name=?", (name,))
    db.execute("UPDATE training_sets SET updated=? WHERE name=?", (time.time(), name))
    db.commit()


def remove(db, name, rel_paths):
    ensure_tables(db)
    db.executemany(
        "DELETE FROM training_set_members WHERE set_name=? AND rel_path=?",
        [(name, rp) for rp in rel_paths])
    db.execute("UPDATE training_sets SET updated=? WHERE name=?", (time.time(), name))
    db.commit()


# -- selection strategies ------------------------------------------------------
## @brief `kinds` is a set of allowed media_kind values ('image', 'video'). None => all.
# YOLO can't train on audio, so callers pass {'image'} or {'image','video'}.
def _kind_clause(kinds, folder=None):
    """! @brief WHERE clause for the media-kind filter and an optional folder prefix
    (e.g. 'admin/boxline23' matches everything at or below that folder)."""
    conds, params = [], []
    if kinds:
        conds.append(f"COALESCE(media_kind,'image') IN ({','.join('?' for _ in kinds)})")
        params += list(kinds)
    folder = (folder or "").strip().strip("/")
    if folder:
        esc = folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conds.append("rel_path LIKE ? ESCAPE '\\'")
        params.append(esc + "/%")
    return ((" WHERE " + " AND ".join(conds)) if conds else ""), params


def _all_paths(db, exclude, kinds=None, folder=None):
    where, params = _kind_clause(kinds, folder)
    rows = db.execute("SELECT rel_path FROM files" + where, params).fetchall()
    return [r["rel_path"] for r in rows if r["rel_path"] not in exclude]


def list_folders(db, kinds=None):
    """! @brief Every folder holding media, with how many files sit at or below it.
    [{folder, count}] sorted by folder."""
    where, params = _kind_clause(kinds)
    counts = {}
    for r in db.execute("SELECT rel_path FROM files" + where, params).fetchall():
        parts = r["rel_path"].split("/")[:-1]
        for i in range(1, len(parts) + 1):
            f = "/".join(parts[:i])
            if f.startswith("."):
                break
            counts[f] = counts.get(f, 0) + 1
    return [{"folder": f, "count": n} for f, n in sorted(counts.items())]


def select_recent(db, n, exclude, kinds=None, folder=None):
    """! @brief Semi-random over the most recent n*2 files by mtime."""
    pool_size = max(n * 2, n)
    where, params = _kind_clause(kinds, folder)
    rows = db.execute(
        "SELECT rel_path FROM files" + where + " ORDER BY mtime DESC LIMIT ?",
        params + [pool_size + len(exclude)]).fetchall()
    pool = [r["rel_path"] for r in rows if r["rel_path"] not in exclude][:pool_size]
    random.shuffle(pool)
    return pool[:n]


def select_random(db, n, exclude, kinds=None, folder=None):
    pool = _all_paths(db, exclude, kinds, folder)
    if len(pool) <= n:
        return pool
    return random.sample(pool, n)


def select_diverse(db, n, exclude, kinds=None, iter_emb=None, folder=None):
    """! @brief Greedy farthest-point sampling over whole-image embeddings.

    Picks a random seed, then repeatedly adds the image whose nearest already-
    picked image is farthest away (max-min cosine distance). Spreads picks across
    embedding space. Falls back to random for any images that have no embedding.

    iter_emb -- iter(db, dim) -> (names, matrix) batches of whole-image
                embeddings; the caller passes the embedding module's service
                function. None (module off) degrades to random.
    """
    dim = None
    if iter_emb:
        try:
            # the picked model's most common vector size (other models' rows are kept alongside)
            tag = getattr(iter_emb, "current_tag", None)
            row = db.execute(
                "SELECT dim, COUNT(*) c FROM image_embeddings WHERE model=? GROUP BY dim ORDER BY c DESC LIMIT 1",
                (tag() if callable(tag) else tag,)).fetchone() if tag else None
            dim = row["dim"] if row else None
        except Exception:
            dim = None
    if not dim:
        # no embeddings computed - nothing to be diverse over
        return select_random(db, n, exclude, kinds, folder)
    allowed = None
    if kinds or folder:
        where, params = _kind_clause(kinds, folder)
        allowed = {r["rel_path"] for r in
                   db.execute("SELECT rel_path FROM files" + where, params).fetchall()}

    names, mats = [], []
    for nm, mat in iter_emb(db, dim):
        for i, rp in enumerate(nm):
            if rp in exclude:
                continue
            if allowed is not None and rp not in allowed:
                continue
            names.append(rp)
            mats.append(mat[i])
    if not names:
        return select_random(db, n, exclude, kinds, folder)
    if len(names) <= n:
        return names

    X = np.stack(mats).astype(np.float32)
    X /= (np.linalg.norm(X, axis=1, keepdims=True) + 1e-8)

    picked = [random.randrange(len(names))]
    # min cosine-distance from each point to the picked set (start: distance to seed)
    dmin = 1.0 - (X @ X[picked[0]])
    for _ in range(n - 1):
        nxt = int(np.argmax(dmin))
        picked.append(nxt)
        dnew = 1.0 - (X @ X[nxt])
        dmin = np.minimum(dmin, dnew)
        dmin[nxt] = -1.0  # never re-pick
    return [names[i] for i in picked]


STRATEGIES = {"recent": select_recent, "random": select_random, "diverse": select_diverse}


def select(db, strategy, n, exclude_all_sets=True, set_name=None, extra_exclude=None,
           kinds=None, iter_emb=None, folder=None):
    """! @brief Return a list of rel_paths chosen by strategy.

    exclude_all_sets -- when True, skip any image that already lives in ANY set,
                        so a new set doesn't re-pick images you've already
                        pulled into another set.
    set_name         -- when given (and not excluding all sets), only that set's
                        own members are excluded (used for topping up one set).
    kinds            -- allowed media_kind values ({'image'} or {'image','video'});
                        None means no filter. Audio is never trainable by YOLO.
    iter_emb         -- embedding iterator for the 'diverse' strategy (see
                        select_diverse); ignored by the others.
    folder           -- only pick from this folder (and its subfolders), e.g.
                        'admin/boxline23'. None/'' = whole library.
    """
    ensure_tables(db)
    n = max(0, int(n))
    if exclude_all_sets:
        exclude = all_member_set(db)
    elif set_name:
        exclude = member_set(db, set_name)
    else:
        exclude = set()
    if extra_exclude:
        exclude |= set(extra_exclude)
    fn = STRATEGIES.get(strategy, select_random)
    if fn is select_diverse:
        return fn(db, n, exclude, kinds, iter_emb=iter_emb, folder=folder)
    return fn(db, n, exclude, kinds, folder=folder)


def create_run(db, strategy, n, exclude_all_sets=True, kinds=None):
    """! @brief DEPRECATED - do not use for the trainer flow.

    This selects + stores members but does NOT copy the images into the set's
    isolated working folder, so edits would fall through to the gallery original.
    The /api/trainer/select route now owns set creation precisely because the
    copy step needs filesystem access (MEDIA_DIR, .jxl + sidecars). Kept only so
    any external caller still resolves; new code should not call it."""
    ensure_tables(db)
    name = next_set_name(db)
    paths = select(db, strategy, n, exclude_all_sets=exclude_all_sets, kinds=kinds)
    create_set(db, name)
    keep(db, name, paths)
    return name, paths