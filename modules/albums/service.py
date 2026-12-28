"""! @file
@brief The `albums` service: albums (named, many-to-many sets of files) and their
membership.

Membership lives in each member's sidecar, as mwg-coll:Collections (the metadata
package's `albums` sidecar part, registered by this module), and is mirrored into
`album_members`. Album-level data (description, sort, cover choice, created) lives in
the `albums` table and is mirrored into the cover file's cim:Data "album" entry; a
member's manual position into its cim:Data "album_positions" {album: n}. A library.sync
pull fills what the tables lack from those. Other modules use this service
(`host.get_service("albums")`, None while the module is off), never the tables' columns
for writes.
"""

import json
import re
import threading
import time

# Album-level data; created by the core before this module existed, so IF NOT EXISTS keeps
# an existing library's rows (missing columns are added by `migrate`).
ALBUMS_DDL = """
CREATE TABLE IF NOT EXISTS albums (
    name        TEXT PRIMARY KEY,
    description TEXT DEFAULT '',
    cover       TEXT DEFAULT '',
    created     REAL,
    sort        TEXT DEFAULT ''
);
"""

# Membership, mirrored from each file's mwg-coll:Collections (rowid order = the file's
# order); `added` and `position` survive a re-index.
MEMBERS_DDL = """
CREATE TABLE IF NOT EXISTS album_members (
    album    TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    added    REAL,
    position INTEGER DEFAULT NULL,
    PRIMARY KEY (album, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_album_members_album ON album_members(album);
CREATE INDEX IF NOT EXISTS idx_album_members_file  ON album_members(rel_path);
"""

# Columns an albums / album_members table from an older core may lack.
_COLUMNS = (
    ("albums", "description", "TEXT DEFAULT ''"),
    ("albums", "cover", "TEXT DEFAULT ''"),
    ("albums", "created", "REAL"),
    ("albums", "sort", "TEXT DEFAULT ''"),
    ("album_members", "added", "REAL"),
    ("album_members", "position", "INTEGER DEFAULT NULL"),
)

# Album sort tokens: an optional "-" (descending) and a key.
SORT_RE = re.compile(r"^-?[a-z_]+$")
# Album-only sort keys (the rest are the search's sort: keys).
SORT_KEYS = ("added", "manual")
# Access levels on an album, lowest first.
LEVEL_RANK = {None: 0, "read": 1, "write": 2, "owner": 3}
_CHUNK = 400


def clean_names(names):
    """! @brief Album names as a de-duplicated list of stripped, non-empty strings
    (a str is one name)."""
    if isinstance(names, str):
        names = [names]
    return list(dict.fromkeys(s for a in (names or []) if (s := str(a).strip())))


def migrate(db, log):
    """! @brief Bring tables made by an older core up to date and fold the retired
    files.albums cache into album_members where a file has no rows yet, then blank that
    column so a later removal is never undone. The column itself is left in place.
    Idempotent; a no-op on a library that never had it."""
    for table, col, decl in _COLUMNS:
        cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    fcols = {r[1] for r in db.execute("PRAGMA table_info(files)").fetchall()}
    if "albums" not in fcols:
        db.commit()
        return 0
    rows = db.execute("SELECT rel_path, albums FROM files "
                      "WHERE albums IS NOT NULL AND albums NOT IN ('', '[]')").fetchall()
    n, now = 0, time.time()
    for r in rows:
        if db.execute("SELECT 1 FROM album_members WHERE rel_path=? LIMIT 1",
                      (r["rel_path"],)).fetchone():
            continue
        try:
            import_names = clean_names(json.loads(r["albums"] or "[]"))
        except ValueError:
            continue
        for name in import_names:
            db.execute("INSERT OR IGNORE INTO albums(name, description, cover, created) "
                       "VALUES (?,'','',?)", (name, now))
            n += db.execute("INSERT OR IGNORE INTO album_members(album, rel_path, added) "
                            "VALUES (?,?,?)", (name, r["rel_path"], now)).rowcount
    if rows:
        db.execute("UPDATE files SET albums='[]' WHERE albums IS NOT NULL AND albums NOT IN ('', '[]')")
    db.commit()
    if n:
        log.info(f"albums: folded {n} membership(s) from the legacy files.albums column")
    return n


def touches(fields):
    """! @brief Whether a metadata change (update_file's `fields`) may have changed a file's
    album membership outside this module's own sidecar part: an XMP patch of mwg-coll (an
    editor, an imported sidecar). The part's own writes reach the mirror through the
    sidecar's after-write hook."""
    return any("mwg-coll" in str(f).lower() for f in fields or ())


def entries(value):
    """! @brief The album entries of a file's cim:Data "album" value (a dict, or a list
    when the file is the cover of several albums)."""
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [e for e in value if isinstance(e, dict)]
    return []


class Albums:

    def __init__(self, host):
        self.host = host
        self.enrichers = []
        self.decorators = []
        self.extra_sorts = []
        # albums the mirror created inside a write transaction not committed yet, per
        # thread: announced once by flush_created() after the commit (a retried
        # transaction makes them again, but they are announced once)
        self._pending = threading.local()

    def _db(self):
        """! @brief The library DB of the current thread."""
        return self.host.db()

    def _log(self):
        return self.host.logger

    def _policies(self, method):
        """! @brief The access policies' `method` callables (ownership answers these)."""
        return [fn for fn in (getattr(p, method, None) for p in self.host.access_policies) if fn]

    def visible_clause(self, alias="a"):
        """! @brief (clauses, params) limiting `albums` rows (as `alias`) to the requester's."""
        clauses, params = [], []
        for fn in self._policies("albums_clause"):
            c, p = fn(alias)
            clauses += c
            params += p
        return clauses, params

    def level(self, name):
        """! @brief The requester's level on an album: the lowest any policy gives
        ("owner" when none says otherwise; None = not visible)."""
        level = "owner"
        for fn in self._policies("album_level"):
            lv = fn(name)
            if LEVEL_RANK[lv] < LEVEL_RANK[level]:
                level = lv
        return level

    def can_edit(self, name):
        """! @brief May the requester change this album (owner or write)?"""
        return self.level(name) in ("owner", "write")

    def info(self, name):
        """! @brief What the policies add to an album row (owner, visibility, level...)."""
        out = {}
        for fn in self._policies("album_info"):
            out.update(fn(name) or {})
        return out

    def event(self, event, **kw):
        """! @brief Tell the policies an album was created / deleted / renamed."""
        for fn in self._policies("album_event"):
            try:
                fn(event, **kw)
            except Exception as e:
                self._log().error(f"album event {event}: {e}")

    def register_enricher(self, fn):
        """! @brief A line under albums in the album list (both front ends draw `notes`).
        @param fn  fn(names) -> {album name: note text}; one query per call."""
        self.enrichers.append({"fn": fn, "module_id": self.host._current_module})

    def enrich(self, rows):
        """! @brief Each album row's `notes` from the enrichers."""
        if not rows or not self.enrichers:
            return rows
        names = [r["name"] for r in rows]
        for e in self.enrichers:
            try:
                notes = e["fn"](names) or {}
            except Exception as ex:
                self._log().error(f"module '{e['module_id']}' album enricher failed: {ex}")
                continue
            for r in rows:
                if notes.get(r["name"]):
                    r.setdefault("notes", []).append(str(notes[r["name"]]))
        return rows

    def register_decorator(self, fn):
        """! @brief A badge and buttons on albums in the Albums tab (ownership's sharing).
        @param fn  fn(rows) -> {album name: {"badge"?: text, "actions"?: [ui_kit.row_action]}};
                   rows are list()'s, of the albums shown."""
        self.decorators.append({"fn": fn, "module_id": self.host._current_module})

    def decorate(self, rows):
        """! @brief {album name: {"badges": [text], "actions": [row action]}} from the decorators."""
        out = {r["name"]: {"badges": [], "actions": []} for r in rows}
        for d in self.decorators:
            try:
                got = d["fn"](rows) or {}
            except Exception as ex:
                self._log().error(f"module '{d['module_id']}' album decorator failed: {ex}")
                continue
            for name, extra in got.items():
                if name in out:
                    if extra.get("badge"):
                        out[name]["badges"].append(str(extra["badge"]))
                    out[name]["actions"] += list(extra.get("actions") or [])
        return out

    def register_sort(self, token, label_key):
        """! @brief Offer a module's sort as an album order ("-rating": highest first).
        @param token      a sort token over a key the module registered (host.register_sort_key).
        @param label_key  the translation key of its label ("rating.ui.sort_desc")."""
        if token not in [t for t, _k in self.extra_sorts]:
            self.extra_sorts.append((token, label_key))

    def names(self, rel):
        """! @brief A file's album names, in the order its sidecar lists them."""
        return [r["album"] for r in self._db().execute(
            "SELECT album FROM album_members WHERE rel_path=? ORDER BY rowid", (rel,))]

    def get_many(self, rels):
        """! @brief {rel: [album names]} of the files that are in any album."""
        out, rels, db = {}, list(rels or ()), self._db()
        for i in range(0, len(rels), _CHUNK):
            chunk = rels[i:i + _CHUNK]
            for r in db.execute("SELECT rel_path, album FROM album_members WHERE rel_path IN (%s) "
                                "ORDER BY rowid" % ",".join("?" * len(chunk)), chunk):
                out.setdefault(r["rel_path"], []).append(r["album"])
        return out

    def exists(self, name):
        return self._db().execute("SELECT 1 FROM albums WHERE name=?", (name,)).fetchone() is not None

    def get(self, name):
        """! @brief One album's own data {name, description, cover (as chosen), sort,
        created}, or None (no access policy)."""
        r = self._db().execute("SELECT name, description, cover, sort, created FROM albums WHERE name=?",
                               (name,)).fetchone()
        return None if r is None else {"name": r["name"], "description": r["description"] or "",
                                       "cover": r["cover"] or "", "sort": r["sort"] or "",
                                       "created": r["created"]}

    def all_names(self):
        """! @brief Every album's name, sorted (no access policy: for settings and jobs)."""
        return [r["name"] for r in self._db().execute("SELECT name FROM albums ORDER BY name")]

    def members(self, name, ordered=True, sort=None):
        """! @brief An album's members (rel_paths that are library files), in its own order
        when `ordered` (or in the order of sort token `sort`), else by path."""
        order, params = self.order(name, sort) if ordered else ("", [])
        return [r["rel_path"] for r in self._db().execute(
            "SELECT files.rel_path FROM files JOIN album_members m0 ON m0.rel_path=files.rel_path "
            f"WHERE m0.album=? ORDER BY {order + ', ' if order else ''}files.rel_path",
            [name, *params])]

    def is_member(self, name, rel):
        return bool(rel) and self._db().execute(
            "SELECT 1 FROM album_members WHERE album=? AND rel_path=?", (name, rel)).fetchone() is not None

    def members_map(self):
        """! @brief {album: {rel_path, ...}} of every album."""
        out = {}
        for r in self._db().execute("SELECT album, rel_path FROM album_members"):
            out.setdefault(r["album"], set()).add(r["rel_path"])
        return out

    def files_in(self, name, column="rel_path"):
        """! @brief (sql, params): `column` is a member of album `name` (for a module's SQL)."""
        return f"{column} IN (SELECT rel_path FROM album_members WHERE album=?)", [name]

    def files_in_any(self, column="rel_path"):
        """! @brief SQL: `column` is a member of some album."""
        return f"{column} IN (SELECT rel_path FROM album_members)"

    def files_in_albums(self, albums_sql, column="rel_path"):
        """! @brief SQL: `column` is a member of one of the albums `albums_sql` selects (a
        parenthesized subquery or list of the caller's, its parameters the caller's too)."""
        return f"{column} IN (SELECT rel_path FROM album_members WHERE album IN {albums_sql})"

    def sync(self, rel, names):
        """! @brief Point one file's album_members rows at `names` (no commit). A re-index
        keeps when the file joined each album and its manual position."""
        names = clean_names(names)
        uf = self.host.update_file
        prev = {r["album"]: (r["added"], r["position"]) for r in self._db().execute(
            "SELECT album, added, position FROM album_members WHERE rel_path=?", (rel,))}
        uf(rel, table="album_members", remove=True, dont_write=True, commit=False)
        now = time.time()
        for n in names:
            if not self.exists(n):
                uf(table="albums", key={"name": n}, set={"created": now},
                   defaults={"description": "", "cover": ""}, dont_write=True, commit=False)
                self._created().setdefault(n, rel)
            added, pos = prev.get(n, (now, None))
            uf(rel, table="album_members", key={"album": n}, set={"added": added or now, "position": pos},
               dont_write=True, commit=False)

    def _created(self):
        """! @brief {album: rel_path} this thread's uncommitted mirror writes created."""
        if not hasattr(self._pending, "created"):
            self._pending.created = {}
        return self._pending.created

    def flush_created(self):
        """! @brief Announce the albums this thread's mirror writes created, once each, after
        their transaction committed (one that was rolled back made nothing: skipped)."""
        pending, self._pending.created = self._created(), {}
        for name, rel in pending.items():
            if self.exists(name):
                self.event("created", name=name, rel_path=rel)

    def refresh(self, rel, abs_path=None):
        """! @brief Re-read a file's membership from its sidecar into the mirror (left as it
        is when the sidecar exists but exiv2 rejects it)."""
        fp = abs_path or self.host.safe_path(self.host.media_dir, rel)
        if not fp:
            return
        md = self.host.get_service("metadata")
        try:
            if md.sidecar.unreadable(fp):
                self._log().warning(f"albums: {rel}: sidecar unreadable, membership kept as it is")
                return
            names = md.sidecar.read_field(fp, "albums") or []
        except Exception as e:
            self._log().warning(f"albums: read {rel}: {e}")
            return
        self.sync(rel, names)
        self._db().commit()
        self.flush_created()

    def salvage(self, rel):
        """! @brief The album names a file's sidecar text names, read leniently (a sidecar
        too broken to parse); [] when there is none."""
        fp = self.host.safe_path(self.host.media_dir, rel)
        sc = self.host.get_service("metadata").sidecar
        try:
            with open(sc.sidecar_path(fp), encoding="utf-8", errors="replace") as f:
                return sc.salvage_collection_names(f.read())
        except (OSError, TypeError):
            return []

    def file_names(self, rel):
        """! @brief A file's album names as its sidecar holds them now (the base of every
        membership change, so a mirror that fell behind - the module was off while files
        were moved or indexed - never drops what the file holds), or None when the file
        is missing or can't be read (its sidecar exiv2 rejects included)."""
        fp = self.host.safe_path(self.host.media_dir, rel)
        if not fp:
            return None
        sc = self.host.get_service("metadata").sidecar
        try:
            if sc.unreadable(fp):
                self._log().warning(f"albums: {rel}: sidecar unreadable, membership left alone")
                return None
            return clean_names(sc.read_field(fp, "albums") or [])
        except Exception as e:
            self._log().warning(f"albums: read {rel}: {e}")
            return None

    def drop(self, rel):
        self.host.update_file(rel, table="album_members", remove=True, dont_write=True)

    def repoint(self, old_rel, new_rel):
        """! @brief A file moved: its rows follow (and the album covers it was)."""
        uf = self.host.update_file
        uf(table="album_members", where=("rel_path=?", (old_rel,)), set={"rel_path": new_rel},
           dont_write=True, commit=False)
        uf(table="albums", where=("cover=?", (old_rel,)), set={"cover": new_rel}, dont_write=True)

    def set_names(self, rel, names):
        """! @brief Set a file's albums (its sidecar, then the mirror).
        @return False when the file is missing or the write failed."""
        fp = self.host.safe_path(self.host.media_dir, rel)
        if not fp:
            return False
        res = self.host.update_file(fp, set={"albums": clean_names(names)})
        self.flush_created()
        return bool(res.get("success"))

    def add_names(self, rel, names):
        """! @brief Add a file to albums by name (never removes; a new name makes an album).
        @return True when the file's albums changed."""
        names = clean_names(names)
        return self._change(rel, lambda cur: cur + [a for a in names if a not in cur])

    def remove_names(self, rel, names):
        """! @brief Take a file out of albums by name. @return True when it changed."""
        drop = set(clean_names(names))
        return self._change(rel, lambda cur: [a for a in cur if a not in drop])

    def _change(self, rel, transform):
        """! @brief One file's membership change, from what its sidecar holds now (never
        the mirror, which may have fallen behind). A file that can't be read is left
        alone; a mirror that disagrees with an unchanged file is brought in step.
        @param transform  fn(current albums) -> new albums. @return True when it changed."""
        cur = self.file_names(rel)
        if cur is None:
            return False
        new = transform(list(cur))
        if new != cur:
            return self.set_names(rel, new)
        if self.names(rel) != cur:
            self.sync(rel, cur)
            self._db().commit()
            self.flush_created()
        return False

    def _apply(self, rel_paths, transform):
        """! @brief An album-membership change for many files (see _change).
        @param transform  fn(current albums) -> new albums. @return how many changed."""
        return sum(1 for rp in rel_paths or () if self._change(rp, transform))

    def add(self, rel_paths, album):
        """! @brief Add files to an album (created if new). @return how many changed."""
        album = str(album or "").strip()
        if not album:
            return 0
        old_cover = self.cover(album)
        n = self._apply(rel_paths, lambda cur: cur if album in cur else cur + [album])
        cur = self._db().execute("INSERT OR IGNORE INTO albums(name, description, cover, created) "
                                 "VALUES (?,'','',?)", (album, time.time()))
        self._db().commit()
        if cur.rowcount:
            self.event("created", name=album)
        if n and self.cover(album) != old_cover:
            self.mirror(album, old_cover=old_cover)
        return n

    def remove(self, rel_paths, album):
        """! @brief Remove files from an album. @return how many changed."""
        album = str(album or "").strip()
        old_cover = self.cover(album)
        n = self._apply(rel_paths, lambda cur: [a for a in cur if a != album])
        self._db().commit()
        if n and self.cover(album) != old_cover:
            self.mirror(album, old_cover=old_cover)
        return n

    def create(self, name, description="", sort="", owner_hint=""):
        """! @brief Create an album when it doesn't exist (no request needed: the library
        pipeline makes albums from a job).
        @param owner_hint  a member's rel_path whose owner owns the new album.
        @return True when it was created.
        @throws ValueError for an unknown sort token."""
        name = str(name or "").strip()
        if not name:
            return False
        sort = self.sort_clean(sort)
        cur = self._db().execute("INSERT OR IGNORE INTO albums(name, description, cover, created, sort) "
                                 "VALUES (?,?,?,?,?)",
                                 (name, str(description or "").strip(), "", time.time(), sort))
        self._db().commit()
        if not cur.rowcount:
            return False
        self.event("created", name=name, rel_path=owner_hint or None)
        self.mirror(name)
        return True

    def delete(self, name):
        """! @brief Delete an album: taken out of every member's sidecar; files stay."""
        members = [r["rel_path"] for r in self._db().execute(
            "SELECT rel_path FROM album_members WHERE album=?", (name,)).fetchall()]
        cover = self.cover(name)
        self.remove(members, name)
        if cover:
            try:
                self.put_entry(cover, name, None)
            except Exception as e:
                self._log().warning(f"album mirror clear {name!r}: {e}")
        self._db().execute("DELETE FROM album_members WHERE album=?", (name,))
        self._db().execute("DELETE FROM albums WHERE name=?", (name,))
        self._db().commit()
        self.event("deleted", name=name)

    def rename(self, old, new):
        """! @brief Rename an album in every member's sidecar, keeping each member's join
        time and position and the album's own data. @return how many files changed."""
        db = self._db()
        kept = {r["rel_path"]: (r["added"], r["position"]) for r in db.execute(
            "SELECT rel_path, added, position FROM album_members WHERE album=?", (old,))}
        old_cover = self.cover(old)
        # each file's own list, so the order it keeps is the file's
        changed = self._apply(kept, lambda cur: list(dict.fromkeys(new if a == old else a for a in cur)))
        row = db.execute("SELECT description, cover, created, sort FROM albums WHERE name=?",
                         (old,)).fetchone()
        if row is not None:
            # re-tagging the members already made a blank row for the new name
            db.execute("INSERT INTO albums(name, description, cover, created, sort) "
                       "VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                       "description=excluded.description, cover=excluded.cover, "
                       "created=excluded.created, sort=excluded.sort",
                       (new, row["description"], row["cover"], row["created"], row["sort"]))
        db.execute("DELETE FROM albums WHERE name=?", (old,))
        db.execute("DELETE FROM album_members WHERE album=?", (old,))
        for rp, (added, pos) in kept.items():
            db.execute("UPDATE album_members SET added=?, position=? WHERE album=? AND rel_path=?",
                       (added, pos, new, rp))
        db.commit()
        for rp, (_added, pos) in kept.items():
            if pos is None:
                continue
            try:
                cur = dict(self.host.core.file_data(rp, "album_positions") or {})
                cur.pop(old, None)
                cur[new] = pos
                self.host.core.set_file_data(rp, "album_positions", cur)
            except Exception as e:
                self._log().warning(f"album position rename {rp}: {e}")
        self.mirror(new, old_cover=old_cover, old_name=old)
        self.event("renamed", old=old, new=new)
        return changed

    def set_description(self, name, description):
        """! @brief Set an album's description (mirrored into its cover file).
        @return the stored text."""
        desc = str(description or "").strip()
        self._db().execute("UPDATE albums SET description=? WHERE name=?", (desc, name))
        self._db().commit()
        self.mirror(name)
        return desc

    def set_cover(self, name, cover):
        """! @brief Choose an album's cover (a member's rel_path; '' = the first member)."""
        old_cover = self.cover(name)
        self._db().execute("UPDATE albums SET cover=? WHERE name=?", (str(cover or ""), name))
        self._db().commit()
        self.mirror(name, old_cover=old_cover)

    def set_sort(self, name, token):
        """! @brief Set an album's grid order. @return the stored token.
        @throws ValueError for an unknown sort token."""
        sort = self.sort_clean(token)
        self._db().execute("UPDATE albums SET sort=? WHERE name=?", (sort, name))
        self._db().commit()
        self.mirror(name)
        return sort

    def reorder(self, name, rel_paths):
        """! @brief Reorder members by hand: the listed members take the slots they already
        hold in the album's current order, in the order given (one page of the grid can
        be reordered alone). The album's sort becomes "manual".
        @return how many positions changed, or None when none of rel_paths is a member."""
        members = self.members(name)
        index = {r: i for i, r in enumerate(members)}
        rels = [r for r in dict.fromkeys(str(x) for x in (rel_paths or ())) if r in index]
        if not rels:
            return None
        new = list(members)
        for slot, rp in zip(sorted(index[r] for r in rels), rels):
            new[slot] = rp
        cur = {r["rel_path"]: r["position"] for r in self._db().execute(
            "SELECT rel_path, position FROM album_members WHERE album=?", (name,))}
        moved = 0
        for i, rp in enumerate(new):
            if cur.get(rp) != i:
                self.set_position(rp, name, i)
                moved += 1
        self._db().execute("UPDATE albums SET sort='manual' WHERE name=?", (name,))
        self._db().commit()
        self.mirror(name)
        return moved

    def list(self):
        """! @brief Every album the requester may see, with its count and cover (the first
        member when unset or stale) and what the policies add."""
        vclauses, vp = self.visible_clause("a")
        where = (" WHERE " + " AND ".join(vclauses)) if vclauses else ""
        rows = self._db().execute(f"""
            SELECT a.name, a.description, a.cover, a.created, a.sort,
                   COUNT(m.rel_path) AS n
            FROM albums a
            LEFT JOIN album_members m ON m.album = a.name
            {where}
            GROUP BY a.name
            ORDER BY a.name COLLATE NOCASE
        """, vp).fetchall()
        return [{"name": r["name"], "description": r["description"] or "",
                 "cover": self.cover(r["name"], r["cover"] or ""), "count": r["n"],
                 "created": r["created"], "sort": r["sort"] or "", **self.info(r["name"])}
                for r in rows]

    def sort_clean(self, token):
        """! @brief Validate an album sort token. @return the token ('' = by path).
        @throws ValueError for an unknown key."""
        tok = str(token or "").strip().lower()
        if not tok:
            return ""
        if not SORT_RE.match(tok):
            raise ValueError(f"bad sort {token!r}")
        key = tok.lstrip("-")
        if key == "manual":
            return "manual"
        if key in SORT_KEYS or key in self.host.sort_keys:
            return tok
        raise ValueError(f"unknown sort key {key!r}")

    def order(self, album, sort=None):
        """! @brief The ORDER BY an album's sort token gives a query over files.
        @param sort  the token; None reads it from the albums table.
        @return (order_sql, params); ('', []) for the default order."""
        if sort is None:
            row = self._db().execute("SELECT sort FROM albums WHERE name=?", (album,)).fetchone()
            sort = (row["sort"] if row else "") or ""
        if not sort:
            return "", []
        desc = sort.startswith("-")
        key = sort.lstrip("-")
        w = "m.album=? AND m.rel_path=files.rel_path"
        if key == "added":
            return f"(SELECT m.added FROM album_members m WHERE {w}) {'DESC' if desc else 'ASC'}", [album]
        if key == "manual":
            # positioned members first, then the rest in the order they joined
            return (f"(SELECT m.position IS NULL FROM album_members m WHERE {w}) ASC, "
                    f"(SELECT m.position FROM album_members m WHERE {w}) ASC, "
                    f"(SELECT m.added FROM album_members m WHERE {w}) ASC"), [album] * 3
        expr = self.host.sort_keys.get(key)
        if callable(expr):
            expr = expr()
        return (f"{expr} {'DESC' if desc else 'ASC'}", []) if expr else ("", [])

    def cover(self, name, cover=None):
        """! @brief An album's effective cover: the chosen one while it is a member, else
        the first member by path ('' for an empty album).
        @param cover  the albums.cover value when the caller has it."""
        db = self._db()
        if cover is None:
            row = db.execute("SELECT cover FROM albums WHERE name=?", (name,)).fetchone()
            cover = (row["cover"] if row else "") or ""
        if cover and db.execute("SELECT 1 FROM album_members WHERE album=? AND rel_path=?",
                                (name, cover)).fetchone():
            return cover
        first = db.execute("SELECT rel_path FROM album_members WHERE album=? "
                           "ORDER BY rel_path LIMIT 1", (name,)).fetchone()
        return first["rel_path"] if first else ""

    def put_entry(self, rel, name, entry, drop=()):
        """! @brief Replace (entry None: remove) album `name`'s entry in a file's cim:Data,
        also dropping entries named in `drop`; writes only on a change."""
        core = self.host.core
        cur = entries(core.file_data(rel, "album"))
        keep = [e for e in cur if e.get("name") != name and e.get("name") not in drop]
        if entry:
            keep.append(entry)
        if keep == cur:
            return
        core.set_file_data(rel, "album", None if not keep else keep[0] if len(keep) == 1 else keep)

    def mirror(self, name, old_cover="", old_name=""):
        """! @brief Mirror an album's description / sort / cover choice into its cover file.
        @param old_cover  the previous carrier, cleared when the cover moved.
        @param old_name   the album's previous name (rename), cleared too.
        Failures are logged: the DB keeps the value either way."""
        try:
            row = self._db().execute("SELECT description, sort, cover FROM albums WHERE name=?",
                                     (name,)).fetchone()
            cover = self.cover(name, row["cover"] if row else "")
            drop = (old_name,) if old_name else ()
            if old_cover and old_cover != cover:
                self.put_entry(old_cover, name, None, drop)
            if not cover or not row:
                return
            entry = None
            if row["description"] or row["sort"] or row["cover"]:
                entry = {"name": name, "description": row["description"] or "",
                         "sort": row["sort"] or "", "cover": row["cover"] == cover}
            self.put_entry(cover, name, entry, drop)
        except Exception as e:
            self._log().warning(f"album mirror {name!r}: {e}")

    def set_position(self, rel, album, pos):
        """! @brief Store a member's manual position (DB and its cim:Data album_positions)."""
        self._db().execute("UPDATE album_members SET position=? WHERE album=? AND rel_path=?",
                           (pos, album, rel))
        self._db().commit()
        try:
            cur = self.host.core.file_data(rel, "album_positions")
            cur = dict(cur) if isinstance(cur, dict) else {}
            if pos is None:
                cur.pop(album, None)
            else:
                cur[album] = pos
            self.host.core.set_file_data(rel, "album_positions", cur or None)
        except Exception as e:
            self._log().warning(f"album position {album!r} {rel}: {e}")

    def restore(self, rel_paths=None):
        """! @brief A sync pull: fill album description / sort / cover and manual positions
        the DB lacks from the members' cim:Data (the first member carrying an album's
        entry wins). Values already in the DB are kept."""
        db = self._db()
        rels = [r["rel_path"] for r in db.execute(
            "SELECT DISTINCT rel_path FROM album_members ORDER BY rel_path")]
        if rel_paths is not None:
            want = set(rel_paths)
            rels = [r for r in rels if r in want]
        seen = set()
        for rel in rels:
            fd = self.host.core.file_data(rel) or {}
            if not fd.get("album") and not fd.get("album_positions"):
                continue
            member_of = set(self.names(rel))
            for e in entries(fd.get("album")):
                n = e.get("name")
                if n not in member_of or n in seen:
                    continue
                seen.add(n)
                db.execute("INSERT OR IGNORE INTO albums(name, description, cover, created) "
                           "VALUES (?,'','',?)", (n, time.time()))
                try:
                    sort = self.sort_clean(e.get("sort"))
                except ValueError:
                    sort = ""
                db.execute("UPDATE albums SET "
                           "description=CASE WHEN COALESCE(description,'')='' THEN ? ELSE description END, "
                           "sort=CASE WHEN COALESCE(sort,'')='' THEN ? ELSE sort END, "
                           "cover=CASE WHEN COALESCE(cover,'')='' THEN ? ELSE cover END "
                           "WHERE name=?",
                           (str(e.get("description") or ""), sort, rel if e.get("cover") else "", n))
            pos = fd.get("album_positions")
            for n, p in (pos.items() if isinstance(pos, dict) else ()):
                if n in member_of and isinstance(p, int):
                    db.execute("UPDATE album_members SET position=? WHERE album=? AND rel_path=? "
                               "AND position IS NULL", (p, n, rel))
            db.commit()

    def stale(self, mark):
        """! @brief What the mirror may have missed while this module was off.
        @param mark  the files rowid the last pass reached (-1: never ran).
        @return (the files rowid to remember now, [rel_path]: the files indexed since the
                mark, then the members whose file is no longer in the library)."""
        db = self._db()
        top = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM files").fetchone()[0]
        rels = [r[0] for r in db.execute(
            "SELECT rel_path FROM files WHERE rowid > ? ORDER BY rowid", (mark,)).fetchall()]
        rels += [r[0] for r in db.execute(
            "SELECT DISTINCT rel_path FROM album_members "
            "WHERE rel_path NOT IN (SELECT rel_path FROM files)").fetchall()]
        return top, rels

    def rebuild(self, rel_paths=None):
        """! @brief Re-read membership from the files (None: every library file)."""
        if rel_paths is None:
            rel_paths = [r[0] for r in self._db().execute("SELECT rel_path FROM files").fetchall()]
        for rel in self.host.thread_manager.paced(rel_paths):
            self.refresh(rel)

    def push(self):
        """! @brief A sync push: write the album-level data the DB holds into the cover
        files again (a mirror write that failed is retried)."""
        for r in self._db().execute("SELECT name FROM albums").fetchall():
            self.mirror(r["name"])
