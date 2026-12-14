"""! @file
@brief The description contract: a file's description (caption) read and written in
its own format, and the dispatcher every other module uses for it.

Contract (each metadata service may expose it as `.description`):

    applies(rel) -> bool              this service is the file's description home
    read(rel) -> str                  the description ('' when none)
    write(rel, text) -> {"success", "changed", "error"?}   ('' clears)

Homes, most specific first (HOMES): video_metadata (the XMP sidecar's dc:description,
else the container's tag; asked first, as .mp4 / .ogg are audio extensions too),
music_metadata (the comment: ID3 COMM, Vorbis COMMENT, MP4 (c)cmt, ASF),
book_metadata (the book's own description: EPUB / PDF / FB2 / DOCX / HTML, else the
sidecar), then this module for everything else: pictures by the MWG rules (sidecar
dc:description, EXIF ImageDescription, IPTC Caption-Abstract, embedded XMP; see
mwg_sync.py).

The dispatcher (`host.get_service("metadata").description`) picks the home and keeps
the files.description column in step: that column is only a mirror for search and
listings (get / get_many read it, never the file). The core knows nothing more of a
description than that column and that update_file(set={"description": ...}) is
routed to a writer: this module registers that writer for every kind that has no
writer of its own, so callers of update_file keep working.
"""
import contextlib
import os
import threading

from . import mwg_sync, xmp_export, xmp_import

## @property HOMES
# Metadata services asked for a file's description home, most specific first; this
# module's own home answers for every file they don't claim.
HOMES = ("video_metadata", "music_metadata", "book_metadata")
## @property FIELD
# The update_file field name and the files column of the mirror.
FIELD = "description"
_CHUNK = 400


def merged(cur, add):
    """! @brief `add` as a new paragraph of `cur`, unless `cur` already contains it.
    @return the combined text (stripped)."""
    cur, add = str(cur or "").strip(), str(add or "").strip()
    if not add or add in cur:
        return cur
    return f"{cur}\n\n{add}" if cur else add


def in_library(host, target):
    """! @brief True when `target` is a path to the file (absolute, or relative to the
    working directory and inside the library), not a library-relative name: the same
    test core update_file applies."""
    t = str(target or "")
    root = os.path.abspath(host.media_dir) + os.sep
    return os.path.isabs(t) or os.path.abspath(t).startswith(root)


class ImageDescription:
    """! @brief This module's description home: every file no other home claims, kept
    in its XMP sidecar plus the MWG copies inside the media file.
    @param host  the module host."""

    def __init__(self, host):
        self.host = host

    def _paths(self, target):
        """! @brief (rel, abs) for a rel or absolute path; abs None outside the library."""
        if in_library(self.host, target):
            return self.host.core.rel(target), str(target)
        return target, self.host.safe_path(self.host.media_dir, target)

    def _mwg_sync_on(self):
        """! @brief The `metadata_mwg_sync` setting (copies inside the media file kept in step)."""
        v = self.host.config.get("metadata_mwg_sync", True)
        return str(v).strip().lower() not in ("0", "false", "no", "off", "")

    # -- the contract ---------------------------------------------------------------------
    def applies(self, target):
        """! @brief The fallback home: every file in the library."""
        return bool(self._paths(target)[1])

    def source(self, target):
        """! @brief {"text", "source"}: the description and the copy it came from."""
        _rel, fp = self._paths(target)
        if not fp or not (os.path.exists(fp) or os.path.exists(mwg_sync.sidecar_path(fp))):
            return {"text": "", "source": ""}
        return mwg_sync.read_description(fp)

    def read(self, target):
        """! @brief The description by the MWG rules ('' when none)."""
        return self.source(target)["text"]

    def write(self, target, text):
        """! @brief Set ('' clears) the description in the sidecar and every copy MWG
        keeps in step: the sidecar's own (ACDSee, Camera Raw) always, the ones inside the
        media file (EXIF / IPTC / embedded XMP / XPComment) while metadata_mwg_sync is on.
        @return {"success", "changed", "error"?}."""
        rel, fp = self._paths(target)
        if not fp:
            return {"success": False, "changed": [], "error": self.host.core.t("errors.file_not_found", None)}
        text = str(text or "").strip()
        out = self.write_sidecar(rel, text)
        if not out.get("success"):
            return out
        changed = list(out.get("changed") or [])
        res = mwg_sync.sync_sidecar_copies(fp, None, text)
        changed += [f"xmp:{k}" for k in res["written"] + res["deleted"]]
        if self._mwg_sync_on():
            res = mwg_sync.sync_embedded(fp, None, text)
            changed += res["written"] + res["deleted"]
            if res["written"] or res["deleted"]:
                self.host.logger.info(f"MWG sync {rel}: wrote {res['written']} deleted {res['deleted']}")
        return {"success": True, "changed": changed}

    # -- the sidecar, for media modules ---------------------------------------------------
    @staticmethod
    def _well_formed(side):
        """! @brief True when the sidecar parses as XML (an XMP patch can go into it)."""
        try:
            with open(side, "rb") as fh:
                return bool(xmp_import.xmp_well_formed(fh.read()))
        except OSError:
            return False

    def read_sidecar(self, target):
        """! @brief The sidecar's dc:description ('' when written blank: cleared), or None
        when the sidecar holds none (or there is no sidecar)."""
        _rel, fp = self._paths(target)
        if not fp:
            return None
        side = mwg_sync._read_sidecar(fp)
        if side is None or mwg_sync.XMP_DESC not in side:
            return None
        return mwg_sync._langalt_text(side[mwg_sync.XMP_DESC]).strip()

    def write_sidecar(self, target, text):
        """! @brief Put the description into the XMP sidecar (created first), through
        update_file; '' writes it blank (cleared), so the file's own stale copies (a
        format exiv2 can't write, MWG sync off) don't come back through the fall-through.
        @return {"success", "changed", "error"?}."""
        rel, fp = self._paths(target)
        if not fp:
            return {"success": False, "changed": [], "error": self.host.core.t("errors.file_not_found", None)}
        uf = self.host.update_file
        side = mwg_sync.sidecar_path(fp)
        if not os.path.isfile(side) or not self._well_formed(side):
            # none yet, or one exiv2 can't patch: the core writes it whole (a malformed
            # one is repaired, or backed up and rebuilt, keeping what it can)
            made = uf(rel, force=True)
            if not made.get("success"):
                return {"success": False, "changed": [],
                        "error": made.get("error") or self.host.core.t("metadata.msg.no_sidecar", None)}
        text = str(text or "").strip()
        res = uf(rel, xmp={mwg_sync.XMP_DESC: text or xmp_export.EMPTY})
        out = {"success": bool(res.get("success")), "changed": list(res.get("changed") or [])}
        if not res.get("success"):
            out["error"] = res.get("error") or self.host.core.t("errors.save_failed", None)
        return out


class Descriptions:
    """! @brief The dispatcher: a file's description through its home, and the
    files.description mirror (`host.get_service("metadata").description`).
    @param host   the module host.
    @param image  this module's own home (ImageDescription)."""

    def __init__(self, host, image):
        self.host = host
        self.image = image
        self._local = threading.local()

    # -- the home -------------------------------------------------------------------------
    def home(self, rel):
        """! @brief The description contract object of a file's home (never None)."""
        for name in HOMES:
            svc = self.host.get_service(name)
            d = getattr(svc, "description", None) if svc is not None else None
            try:
                if d is not None and d.applies(rel):
                    return d
            except Exception as e:
                self.host.logger.warning(f"description: {name}.description.applies({rel}): {e}")
        return self.image

    def applies(self, rel):
        """! @brief Every file has a description home."""
        return self.image.applies(rel)

    # -- reading ----------------------------------------------------------------------------
    def read(self, rel):
        """! @brief The description from the file itself, through its home ('' when none)."""
        rel = self._rel(rel)
        try:
            return str(self.home(rel).read(rel) or "")
        except Exception as e:
            self.host.logger.warning(f"description read {rel}: {e}")
            return ""

    def get(self, rel):
        """! @brief The mirrored description (files.description; no file read)."""
        rel = self._rel(rel)
        return self.get_many([rel]).get(rel, "")

    def get_many(self, rels):
        """! @brief {rel: mirrored description} for the indexed files among `rels`."""
        out, rels, db = {}, [self._rel(r) for r in (rels or ()) if r], self.host.db()
        for i in range(0, len(rels), _CHUNK):
            chunk = rels[i:i + _CHUNK]
            for r in db.execute("SELECT rel_path, description FROM files WHERE rel_path IN (%s)"
                                % ",".join("?" * len(chunk)), chunk).fetchall():
                out[r["rel_path"]] = r["description"] or ""
        return out

    # -- writing ----------------------------------------------------------------------------
    def write(self, rel, text):
        """! @brief Set ('' clears) a file's description in its home, then the mirror.
        @return {"success", "changed", "error"?, "description"}."""
        rel = self._rel(rel)
        text = str(text or "").strip()
        self._local.busy = getattr(self._local, "busy", 0) + 1
        try:
            res = self.home(rel).write(rel, text) or {"success": False, "changed": []}
        except Exception as e:
            self.host.logger.error(f"description write {rel}: {type(e).__name__}: {e}")
            res = {"success": False, "changed": [],
                   "error": self.host.core.t("errors.failed_with", None, error=f"{type(e).__name__}: {e}")}
        finally:
            self._local.busy -= 1
        if res.get("success"):
            self.mirror(rel, text)
        return {**res, "description": text if res.get("success") else self.get(rel)}

    def append(self, rel, text):
        """! @brief Add `text` as a new paragraph (skipped when the description already
        contains it). @return as write; "changed" empty when nothing was added."""
        rel = self._rel(rel)
        cur = self.read(rel)
        new = merged(cur, text)
        if new == cur.strip():
            return {"success": True, "changed": [], "description": cur}
        return self.write(rel, new)

    def clear(self, rel):
        """! @brief Remove a file's description. @return as write."""
        return self.write(rel, "")

    # -- the mirror -------------------------------------------------------------------------
    def mirror(self, rel, text):
        """! @brief Put a description into the file's files row (DB only)."""
        self.host.update_file(self._rel(rel), db={FIELD: str(text or "")}, dont_write=True)

    def refresh(self, rel, abs_path=None, adopt=False):
        """! @brief Re-read a file's description into the mirror. @return the text.
        @param adopt  first copy what the file's own copies say into its sidecar, when the
                      home can (indexing: the sidecar becomes the one home)."""
        rel = self._rel(rel)
        if adopt:
            take = getattr(self.home(rel), "adopt", None)
            if take is not None:
                with self.quiet():
                    try:
                        take(rel)
                    except Exception as e:
                        self.host.logger.warning(f"description: adopting {rel}: {e}")
        text = self.read(abs_path or rel)
        if self.get(rel) != text:
            self.mirror(rel, text)
        return text

    @contextlib.contextmanager
    def quiet(self):
        """! @brief Writes in this block are this module's own: the change listener does
        not treat them as one copy edited."""
        self._local.busy = getattr(self._local, "busy", 0) + 1
        try:
            yield
        finally:
            self._local.busy -= 1

    def writing(self):
        """! @brief True while this thread is inside write() (its own events are not
        copy edits to bring back in step)."""
        return bool(getattr(self._local, "busy", 0))

    # -- the sidecar, for media modules whose format has no home (video containers) -------
    def read_sidecar(self, rel):
        """! @brief The sidecar's dc:description, or None when the sidecar doesn't say."""
        return self.image.read_sidecar(rel)

    def write_sidecar(self, rel, text):
        """! @brief Put the description into the sidecar (created when needed), stamped
        reconciled. @return {"success", "changed", "error"?}."""
        return self.image.write_sidecar(rel, text)

    # -- helpers --------------------------------------------------------------------------
    def _rel(self, target):
        """! @brief A rel path for a rel or absolute path."""
        return self.host.core.rel(target) if in_library(self.host, target) else str(target)

