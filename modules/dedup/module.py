"""! @file
@brief Dedup module - naive backbone + pair-scorer registry.
======================================================================
Owns the deduplication surface: the naive sha256 + perceptual-hash
pipeline is the forced backbone, and this module exposes a PAIR-SCORER
REGISTRY that optional modules inject into. It also owns the dedup UI
(modal + dedup.js) and the 'dedup' auth feature.

Pipeline (as designed):
  1. naive runs everything EXCEPT the final pixel/bitwise confirm: sha256
     exact grouping, then phash 8-bit guard -> 32-bit verify -> candidate
     pairs grouped into "similar" groups.
  2. each candidate PAIR is offered to the registered pair-scorers; the
     first that returns a probability wins (priority order). Pairs no scorer
     answers fall to the naive pixel compare (bytewise equal -> 1.0, else
     log-scaled mean abs diff of area-downsampled copies).
  3. the final pixel/bitwise confirm runs only for pairs the scorer (or
     naive) rated >0.99.

A pair-scorer registers:
    id            "heuristic" | "cnn" | ...
    label
    available()   -> bool
    priority      int (higher first; CNN over heuristic)
    score(ctx)    -> float 0..1 | None
      ctx: {ref_bgr, other_bgr, is_video, ref_frames, other_frames}
      return None to defer to the next scorer.
    kinds         optional tuple of media kinds it judges, from "image",
                  "anim" (<= 30 frames, HEURDU), "video" (HEURDUV), "audio"
                  (HEARDU). Default ("image", "anim", "video") = what a
                  scorer saw before kinds existed. Temporal / audio ctx add
                  {kind, ref_path, other_path, ref_sig, other_sig, ref_anim,
                  other_anim, ref_seq, other_seq, ref_pcm, other_pcm}, all
                  decoded lazily on first get().

The registry is published as the "dedup_scorers" service so the
heuristic (modules/dedup_heuristic) and CNN (modules/dedup_cnn) modules
find it via host.get_service.
"""

import numpy as np


from .dedup_core import CONFIRM_THRESHOLD   # noqa: F401 (pairs at least this rated are confirmed bytewise)


def _naive(naive_score, ctx):
    """! @brief naive_score is a constant or a callable(ctx) -> prob (pixel compare)."""
    if callable(naive_score):
        try:
            return float(naive_score(ctx))
        except Exception:
            return None
    return naive_score


_DEFAULT_KINDS = ("image", "anim", "video")


def ctx_kind(ctx):
    k = ctx.get("kind")
    return k if k else ("video" if ctx.get("is_video") else "image")


class ScorerRegistry:
    def __init__(self):
        self._scorers = []
        self._errors = {}                 # scorer id -> last "Type: message" it raised
        self.logger = None

    def _fail(self, s, e):
        """! @brief A scorer raised: remember why (dedup reports it) and log each new reason once."""
        sid = self._attr(s, "id")
        msg = f"{type(e).__name__}: {e}"
        if self._errors.get(sid) != msg and self.logger is not None:
            self.logger.warning(f"dedup scorer '{sid}' failed: {msg}", exc_info=e)
        self._errors[sid] = msg

    def errors(self):
        """! @brief {scorer id: last failure reason} since clear_errors()."""
        return dict(self._errors)

    def clear_errors(self):
        self._errors.clear()

    def register(self, scorer):
        self._scorers.append(scorer)
        self._scorers.sort(key=lambda s: -self._attr(s, "priority", 0))
        return self._attr(scorer, "id")

    def _attr(self, s, name, default=None):
        return s.get(name, default) if isinstance(s, dict) else getattr(s, name, default)

    def available_scorers(self):
        out = []
        for s in self._scorers:
            av = self._attr(s, "available")
            try:
                ok = bool(av()) if callable(av) else True
            except Exception:
                ok = False
            out.append({"id": self._attr(s, "id"), "label": self._attr(s, "label"),
                        "available": ok, "priority": self._attr(s, "priority", 0)})
        return out

    def has_any(self):
        for s in self._scorers:
            av = self._attr(s, "available")
            try:
                if not callable(av) or av():
                    return True
            except Exception:
                continue
        return False

    def _kinds(self, s):
        return tuple(self._attr(s, "kinds") or _DEFAULT_KINDS)

    def tag_for(self, kind):
        """! @brief tag() restricted to scorers that judge `kind` ("naive" when none)."""
        for s in self._scorers:
            if kind not in self._kinds(s):
                continue
            av = self._attr(s, "available")
            try:
                if callable(av) and not av():
                    continue
            except Exception:
                continue
            t = self._attr(s, "tag")
            try:
                return str(t() if callable(t) else (t or self._attr(s, "id")))
            except Exception:
                return str(self._attr(s, "id"))
        return "naive"

    def tag(self):
        """! @brief Identity of the scorer that would answer an IMAGE pair now
        ("cnn:medium"), the key the image verdict cache is stored under.
        Scorers for other kinds only (HEURDUV, HEARDU) never count here."""
        return self.tag_for("image")

    def score_group(self, imgs, naive_score=1.0):
        """! @brief NxN matrix of pair scores for a group of decoded BGR images. The
        first available scorer offering score_group(imgs) -> matrix answers;
        otherwise every pair goes through score_pairs. Diagonal = 1.
        Returns (matrix, who): who is the id of the scorer that produced
        every pair, "naive" if any pair fell through to naive_score, or
        "mixed" when several scorers shared the pairs."""
        n = len(imgs)
        for s in self._scorers:
            fg = self._attr(s, "score_group")
            av = self._attr(s, "available")
            if not callable(fg) or "image" not in self._kinds(s):
                continue
            try:
                if callable(av) and not av():
                    continue
                m = fg(imgs)
                if m is not None:
                    return m, self._attr(s, "id")
            except Exception as e:
                self._fail(s, e)
                continue
        m = np.eye(n, dtype=np.float32)
        pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
        res = self.score_pairs([{"is_video": False, "ref_bgr": imgs[i], "other_bgr": imgs[j]} for i, j in pairs],
                               naive_score=naive_score)
        for (i, j), (p, _) in zip(pairs, res):
            m[i, j] = m[j, i] = 0.0 if p is None else float(p)
        ids = {w for _, w in res}
        who = "naive" if "naive" in ids else (ids.pop() if len(ids) == 1 else "mixed")
        return m, who

    def score_pairs(self, ctxs, naive_score=None):
        """! @brief Batched score_pair: scorers offering score_batch(ctxs) -> [prob|None]
        take the whole list at once; the rest are asked one by one. Returns
        [(prob, scorer_id)] aligned with ctxs. naive_score is a float or a
        callable(ctx) -> prob used for pairs no scorer answered."""
        out, who = [None] * len(ctxs), [None] * len(ctxs)
        for s in self._scorers:
            kinds = self._kinds(s)
            todo = [i for i, p in enumerate(out) if p is None and ctx_kind(ctxs[i]) in kinds]
            if not todo:
                continue
            av = self._attr(s, "available")
            try:
                if callable(av) and not av():
                    continue
            except Exception:
                continue
            sid = self._attr(s, "id")
            fb, fn = self._attr(s, "score_batch"), self._attr(s, "score")
            res = None
            if callable(fb):
                try:
                    res = fb([ctxs[i] for i in todo])
                except Exception as e:
                    self._fail(s, e)
                    continue                  # same failure would repeat per pair
            if res is None and callable(fn):
                res = []
                for i in todo:
                    try:
                        res.append(fn(ctxs[i]))
                    except Exception as e:
                        self._fail(s, e)
                        res.append(None)
            for i, p in zip(todo, res or []):
                if p is not None:
                    out[i], who[i] = float(p), sid
        return [(p, w) if p is not None else (_naive(naive_score, c), "naive")
                for p, w, c in zip(out, who, ctxs)]

    def score_pair(self, ctx, naive_score=None):
        """! @brief Run scorers in priority order; first non-None prob wins. Falls back
        to naive_score when no scorer answers. Returns (prob, scorer_id)."""
        for s in self._scorers:
            if ctx_kind(ctx) not in self._kinds(s):
                continue
            av = self._attr(s, "available")
            try:
                if callable(av) and not av():
                    continue
            except Exception:
                continue
            fn = self._attr(s, "score")
            if not callable(fn):
                continue
            try:
                p = fn(ctx)
            except Exception as e:
                self._fail(s, e)
                p = None
            if p is not None:
                return float(p), self._attr(s, "id")
        return _naive(naive_score, ctx), "naive"


from . import dedup_core as core
from . import dedup_endpoints
from . import media_sig

MANIFEST = {
    "id":          "dedup",
    "name":        "Duplicate detection",
    "version":     "1.0.3",
    "description": "Naive duplicate detection (sha256 + perceptual hash) and a "
                   "pair-scorer registry that heuristic/CNN modules refine. "
                   "Owns the dedup panel.",
    "core":        False,          # forced-on in practice; the backbone of dedup
    "requires":    [],
    "after":       ["music", "rating", "tagging"],
    "pip":         [],
    "assets":      ["dedup.js"],
}


# All dedup state lives in tables this module owns (was in the core schema).
# dup_samples / dup_cnn_* are the feedback stores the scorer modules train
# from; dedup_core is the only writer, so they live here with it.
_DDL = """
CREATE TABLE IF NOT EXISTS dedup_groups (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT NOT NULL,
    members   TEXT NOT NULL,
    scores    TEXT NOT NULL DEFAULT '[]',
    created   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS dedup_checkpoint (
    id            INTEGER PRIMARY KEY CHECK (id=1),
    file_count    INTEGER,
    hashed_count  INTEGER,
    stage         TEXT,
    created       REAL,
    scorer        TEXT
);


-- Pair verdicts of the current scorer, keyed on content hashes so a rescan
-- only scores pairs it has not judged yet. Cleared by a forced rescan.
CREATE TABLE IF NOT EXISTS dedup_verdicts (
    model  TEXT NOT NULL,
    a      TEXT NOT NULL,
    b      TEXT NOT NULL,
    prob   REAL NOT NULL,
    PRIMARY KEY (model, a, b)
);

-- Persistent "never group these two together" pairs.
-- Stored with a < b so lookups are a single normalised query.
CREATE TABLE IF NOT EXISTS dedup_exclusions (
    a    TEXT NOT NULL,
    b    TEXT NOT NULL,
    PRIMARY KEY (a, b)
);
CREATE INDEX IF NOT EXISTS idx_excl_a ON dedup_exclusions(a);
CREATE INDEX IF NOT EXISTS idx_excl_b ON dedup_exclusions(b);

-- Feature vectors + labels for the duplicate heuristic.
-- label 1 = user merged them (true duplicate),
-- label 0 = user said "not a duplicate".
CREATE TABLE IF NOT EXISTS dup_samples (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    feat    TEXT NOT NULL,
    label   INTEGER NOT NULL,
    created REAL NOT NULL
);

-- Encoded image-pair tensors + labels for the Siamese dup-CNN.
-- Separate from dup_samples: the CNN needs pixels, not 9-float features.
CREATE TABLE IF NOT EXISTS dup_cnn_samples (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    blob    BLOB NOT NULL,
    label   INTEGER NOT NULL,
    created REAL NOT NULL
);

-- Encoded video clip-pair volumes + labels for the 3D Siamese dup-CNN.
-- Separate again: these blobs are [C,T,H,W] clip tensors, not frame pairs.
CREATE TABLE IF NOT EXISTS dup_cnn_video_samples (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    blob    BLOB NOT NULL,
    label   INTEGER NOT NULL,
    created REAL NOT NULL
);

-- Temporal / audio dedup signatures (media_sig), one row per library file
-- the scan has classified. kind: still | anim | video | audio. sig is the
-- packed per-step hashes (NULL for stills, or when decoding failed: such a
-- video falls back to the poster-frame image path). Keyed on mtime so a
-- rescan only decodes changed files.
CREATE TABLE IF NOT EXISTS dedup_media_sig (
    rel_path  TEXT PRIMARY KEY,
    mtime     REAL,
    kind      TEXT NOT NULL,
    n_src     INTEGER,
    duration  REAL,
    sha256    TEXT,
    sig       BLOB
);
"""


def _migrate_scores(db):
    """! @brief Older DBs predate the scores column on dedup_groups."""
    try:
        db.execute("ALTER TABLE dedup_groups ADD COLUMN scores TEXT NOT NULL DEFAULT '[]'")
        db.commit()
    except Exception:
        pass
    # Which scorer produced the stored groups, so a retrained / newly picked
    # model re-scores instead of serving results from the previous one.
    try:
        db.execute("ALTER TABLE dedup_checkpoint ADD COLUMN scorer TEXT")
        db.commit()
    except Exception:
        pass


def register(host):
    core.HOST = host
    media_sig.bind(host.media)
    registry = ScorerRegistry()
    registry.logger = host.logger
    host.provide_service("dedup_scorers", registry)
    # labelled training samples (dup_*) exist only here; exclusions are also kept in both
    # files of the pair (Xmp.cim.Data "dedup"); groups, verdicts and signatures recompute
    host.add_table(_DDL, kind="state", check=_migrate_scores)
    # Core tells us when a file is gone; groups that referenced it shrink.
    host.on("file.deleted", lambda rel_path: core.remove_file(rel_path))
    host.on("file.renamed", core.rename_exclusions)
    host.on("library.sync", core.on_library_sync)
    host.add_asset("dedup.js")
    host.register_app_modal("dedup_modal.html")
    # the header's Dupes button opens the dialog above (texts: buttons.dupes in locales/)
    host.add_button("header_tools", "dupes", "Dupes", web_call="runDedup(false)", needs=None,
                    feature="dedup", title="Find duplicate files")
    # The naive pipeline endpoints (/api/dedup + siblings) live in
    # dedup_endpoints; register them here.
    dedup_endpoints.register(host)
    host.register_feature("dedup", "Duplicate detection (read=view, write=run)",
                          section="dedup", section_label="Dupes / dedup",
                          default="write", role_defaults={"viewer": "read"})
    host.logger.info("dedup module: naive backbone + scorer registry registered")
