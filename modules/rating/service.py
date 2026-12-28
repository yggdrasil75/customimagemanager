"""! @file
@brief The `rating` service: star ratings per file.

A user rating lives in the file (EXIF Rating / RatingPercent, see stars.py), read and
written through the metadata service (`metadata.read` / `metadata.write`, which end in
the metadata package's EXIF writer), and is mirrored into the `ratings` table with the
IQA estimate (DB only, recomputable).
The user rating always wins over the estimate. Other modules read and write ratings
through this service (`host.get_service("rating")`, None while the module is off)
or the `rating` feature, never through the table's columns.
"""

import os

from . import stars as S

DDL = """
CREATE TABLE IF NOT EXISTS ratings (
    rel_path    TEXT PRIMARY KEY,
    user_stars  INTEGER,            -- 1..5 user rating (mirrored from the file), NULL if none
    iqa_stars   INTEGER,            -- 0..5 IQA estimate (half stars kept), NULL if unscored
    iqa_raw     REAL,               -- model's native score, for reference
    iqa_model   TEXT                -- which IQA model produced iqa_*
);
"""

## @property EFFECTIVE_SQL
# The effective rating of `files` rows as an SQL expression (user, else IQA; NULL = none).
EFFECTIVE_SQL = ("(SELECT COALESCE(r.user_stars, r.iqa_stars) FROM ratings r "
                 "WHERE r.rel_path = files.rel_path)")
## @property USER_SQL
# The user rating of `files` rows as an SQL expression (NULL = unrated).
USER_SQL = "(SELECT r.user_stars FROM ratings r WHERE r.rel_path = files.rel_path)"

_CHUNK = 400


def _record(row):
    """! @brief A ratings row (or None) as the service's record."""
    user = row["user_stars"] if row is not None else None
    iqa = row["iqa_stars"] if row is not None else None
    return {"stars": user, "iqa": iqa, "user": user is not None,
            "effective": user if user is not None else iqa}


class Rating:
    """! @brief Star ratings: the file's own user rating plus the IQA estimate."""

    def __init__(self, host):
        self.host = host

    # -- reads (the table; no file reads) -----------------------------------------------------
    def get(self, rel):
        """! @brief {"stars": user 1..5 | None, "iqa": estimate | None, "user": bool,
        "effective": user, else estimate, else None}."""
        row = self.host.db().execute(
            "SELECT user_stars, iqa_stars FROM ratings WHERE rel_path=?", (rel,)).fetchone()
        return _record(row)

    def get_many(self, rels):
        """! @brief {rel: record} (as get) for the files that have a ratings row."""
        out, rels, db = {}, list(rels or ()), self.host.db()
        for i in range(0, len(rels), _CHUNK):
            chunk = rels[i:i + _CHUNK]
            for r in db.execute("SELECT rel_path, user_stars, iqa_stars FROM ratings WHERE rel_path IN (%s)"
                                % ",".join("?" * len(chunk)), chunk).fetchall():
                out[r["rel_path"]] = _record(r)
        return out

    def user_stars(self, rels=None):
        """! @brief {rel: user stars} of the rated files among `rels` (None: the library)."""
        db = self.host.db()
        rels = None if rels is None else list(rels)
        if rels is not None and len(rels) <= _CHUNK * 4:
            return {k: v["stars"] for k, v in self.get_many(rels).items() if v["stars"] is not None}
        every = {r["rel_path"]: r["user_stars"] for r in db.execute(
            "SELECT rel_path, user_stars FROM ratings WHERE user_stars IS NOT NULL").fetchall()}
        if rels is None:
            return every
        want = set(rels)                     # a large list (the whole library): one read, filtered
        return {k: v for k, v in every.items() if k in want}

    @staticmethod
    def files_rated(column="rel_path", max_stars=None):
        """! @brief (sql, params): `column` is a file with a user rating (of at most
        `max_stars` when given), for a module's own query."""
        sql = f"{column} IN (SELECT rel_path FROM ratings WHERE user_stars IS NOT NULL"
        if max_stars is None:
            return sql + ")", []
        return sql + " AND user_stars <= ?)", [int(max_stars)]

    # -- writes ---------------------------------------------------------------------------------
    def set(self, rel, stars):
        """! @brief Set (1..5) or clear (None / 0) a file's user rating: the file first, then
        the mirror. @return {"success", "stars", "changed", "error"?}."""
        try:
            stars = S.clamp(stars)
        except (TypeError, ValueError):
            return {"success": False, "stars": None, "changed": False, "error": self.host.core.t("rating.msg.bad_stars", None)}
        fp = self.host.safe_path(self.host.media_dir, rel)
        if not fp or not os.path.exists(fp):
            return {"success": False, "stars": None, "changed": False, "error": self.host.core.t("errors.file_not_found", None)}
        before = self.get(rel)["stars"]
        res = self.host.get_service("metadata").write(fp, S.patch(stars)) or {}
        if not res.get("success"):
            self.host.logger.error(f"rating write {rel}: {res.get('error')}")
            return {"success": False, "stars": before, "changed": False,
                    "error": res.get("error") or "write failed"}
        self._mirror(rel, stars)
        return {"success": True, "stars": stars, "changed": stars != before}

    def set_iqa(self, rel, stars, raw=None, model=None, commit=False):
        """! @brief Store an IQA estimate (DB only, never written to the file)."""
        self.host.update_file(rel, table="ratings",
                              set={"iqa_stars": stars, "iqa_raw": raw, "iqa_model": model},
                              dont_write=True, commit=commit)

    # -- the mirror follows the files -----------------------------------------------------------
    def _mirror(self, rel, stars):
        """! @brief Put a file's user rating into its ratings row."""
        self.host.update_file(rel, table="ratings", set={"user_stars": stars}, dont_write=True)

    def read(self, rel):
        """! @brief The user rating the file itself carries (1..5, None when unrated), read
        through the metadata service; the mirror is not consulted."""
        fp = rel if os.path.isabs(str(rel)) else self.host.safe_path(self.host.media_dir, rel)
        if not fp or not os.path.exists(fp):
            return None
        try:
            return S.from_values(self.host.get_service("metadata").read(fp, S.KEYS))
        except Exception as e:
            self.host.logger.warning(f"rating: read {rel}: {e}")
            return None

    def refresh(self, rel, abs_path=None):
        """! @brief Re-read a file's user rating into the mirror. @return the stars."""
        fp = abs_path or self.host.safe_path(self.host.media_dir, rel)
        if not fp or not os.path.exists(fp):
            return None
        stars = self.read(fp)
        if stars is None and not self.host.db().execute(
                "SELECT 1 FROM ratings WHERE rel_path=?", (rel,)).fetchone():
            return None                       # unrated and nothing to clear: no empty row
        if stars != self.get(rel)["stars"]:
            self._mirror(rel, stars)
        return stars

    def rebuild(self, rel_paths=None):
        """! @brief Re-read the user rating of these files, or of every file (None)."""
        if rel_paths is None:
            rel_paths = [r[0] for r in self.host.db().execute("SELECT rel_path FROM files").fetchall()]
        for rel in self.host.thread_manager.paced(rel_paths):
            try:
                self.refresh(rel)
            except Exception as e:
                self.host.logger.warning(f"rating refresh {rel}: {e}")

    def drop(self, rel):
        """! @brief Forget a deleted file's row."""
        self.host.update_file(rel, table="ratings", remove=True, dont_write=True)

    def repoint(self, old_rel, new_rel):
        """! @brief Move a renamed file's row."""
        self.host.update_file(table="ratings", where=("rel_path=?", (old_rel,)),
                              set={"rel_path": new_rel}, dont_write=True)
