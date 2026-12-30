"""! @file
@brief embedding module - image embeddings, clustering, semantic search.
======================================================================

Owns the embedding surface: whole-image embeddings (local CNN or OAI),
clustering, concept maps (heuristics), and semantic/text search.
All endpoints registered via the host; no core manager.py edits needed.
"""

MANIFEST = {
    "id":          "embedding",
    "name":        "Image Embeddings",
    "version":     "1.1.3",
    "description": "Whole-image embeddings, clustering, concept maps, and semantic search. Adds the Review tab.",
    "core":        False,
    "requires":    [],
    "after":       ["tagging"],
    "pip":         [],
    "assets":      ["embedding.js", "embedding.css", "semantic_filter.js", "image_search.js"],
}

import json
import os
import re
import tempfile
import threading
import time
from collections import Counter, OrderedDict

import numpy as np
from flask import request, jsonify


import object_grouping as og
from modules.model_broker import NoProviderError
from optional_deps import optional_import

_torch, _HAVE_TORCH = optional_import("torch", quiet=True)    # the local CNN embedder needs it


class _PartialFailure(RuntimeError):
    """! @brief Some files of a background batch failed: the host skips only
    `.failed` for the session and counts the rest as done."""

    def __init__(self, failed, msg):
        super().__init__(msg)
        self.failed = list(failed)

cv2, _HAVE_CV2 = optional_import("cv2")


def register(host):
    # -- auth features ------------------------------------------------------
    def tr(key, **params):
        """! @brief This module's text `key` ("embedding.<key>" in locales/) in the request's language."""
        return host.core.t("embedding." + key, None, **params)

    host.register_feature("tab.review", "Review tab (embeddings, clustering, search)",
                          section="gallery_tabs", section_label="Gallery tabs",
                          default="read", role_defaults={"viewer": "read"})

    # -- assets -------------------------------------------------------------
    host.add_asset("embedding.js", kind="js", module_id="embedding")
    host.add_asset("embedding.css", kind="css", module_id="embedding")
    host.add_asset("image_search.js", kind="js", module_id="embedding")
    host.add_asset("semantic_filter.js", kind="js", module_id="embedding")

    # -- settings (shared OAI keys; the core AI pane renders them) ----------

    # -- semantic search tuning ---------------------------------------------
    _clamp = lambda lo, hi, d: (lambda v: max(lo, min(hi, float(v if v not in (None, "") else d))))
    host.add_config_key("semantic_relative_cutoff", default=0.75, validate=_clamp(0.0, 1.0, 0.75))
    host.add_config_key("semantic_min_score", default=0.0, validate=_clamp(-1.0, 1.0, 0.0))
    host.add_config_key("semantic_negative_weight", default=0.7, validate=_clamp(0.0, 2.0, 0.7))
    host.add_settings_field(key="semantic_relative_cutoff", label="Semantic search: keep hits within this fraction of the best",
                            kind="number", pane="module",
                            help="0 = no cutoff.")
    host.add_settings_field(key="semantic_min_score", label="Semantic search: absolute minimum score",
                            kind="number", pane="module",
                            help="Extra floor on the raw cosine score. Model-specific; 0 = off.")
    host.add_settings_field(key="semantic_negative_weight", label="Semantic search: weight of -negative terms",
                            kind="number", pane="module",
                            help="'sem:man -woman' subtracts this x the similarity to 'woman'.")
    host.add_config_key("semantic_filter_threshold", default=0.0, validate=_clamp(-1.0, 1.0, 0.0))
    host.add_config_key("semantic_filter_top", default=0,
                        validate=lambda v: max(0, int(float(v if v not in (None, "") else 0))))
    host.add_settings_field(key="semantic_filter_threshold", label="about: filter: minimum similarity",
                            kind="number", pane="module",
                            help="0 = automatic.")
    host.add_settings_field(key="semantic_filter_top", label="about: filter: keep at most N files",
                            kind="number", pane="module",
                            help="Cap on how many files about: keeps (the best scoring ones); 0 = no cap.")

    # -- database tables ----------------------------------------------------
    ## @brief One row per (image, model): switching embedding models keeps every
    # model's vectors, so going to a bigger model and back later costs nothing
    # for images already embedded in that space.
    def _migrate_embeddings(db):
        pk = [r["name"] for r in db.execute("PRAGMA table_info(image_embeddings)").fetchall() if r["pk"]]
        if pk == ["rel_path"]:
            db.executescript("""
                ALTER TABLE image_embeddings RENAME TO image_embeddings_v1;
                CREATE TABLE image_embeddings(
                    rel_path TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL,
                    model TEXT NOT NULL DEFAULT '', mtime REAL, updated REAL,
                    PRIMARY KEY (rel_path, model));
                INSERT OR IGNORE INTO image_embeddings(rel_path, dim, vec, model, mtime, updated)
                    SELECT rel_path, dim, vec, COALESCE(model, ''), mtime, updated FROM image_embeddings_v1;
                DROP TABLE image_embeddings_v1;
            """)
        # (model, dim, rel_path): the library scans (_iter_embeddings_ordered) walk one
        # space in rel_path order straight off this index. The old (model, dim) index
        # made every page sort the whole space - vector blobs included - in a temp
        # b-tree (temp_store=MEMORY), and it is a prefix of this one.
        db.execute("CREATE INDEX IF NOT EXISTS idx_emb_model_path ON image_embeddings(model, dim, rel_path)")
        db.execute("DROP INDEX IF EXISTS idx_emb_model")
        db.commit()
    host.add_table("""
        CREATE TABLE IF NOT EXISTS image_embeddings(
            rel_path TEXT NOT NULL,
            dim      INTEGER NOT NULL,
            vec      BLOB    NOT NULL,
            model    TEXT    NOT NULL DEFAULT '',
            mtime    REAL,
            updated  REAL,
            PRIMARY KEY (rel_path, model))
    """, kind="cache", check=_migrate_embeddings)
    # What each picked model said about itself the last time it was loaded: its
    # vector space and whether it also embeds text. Status checks read this instead
    # of loading the model just to ask (which downloaded models nobody asked for).
    host.add_table("""
        CREATE TABLE IF NOT EXISTS embed_spaces(
            pick     TEXT PRIMARY KEY,           -- cap|provider|size|type
            space    TEXT NOT NULL DEFAULT '',
            text     INTEGER NOT NULL DEFAULT 0,
            updated  REAL)
    """, kind="cache")
    host.add_table("""
        CREATE TABLE IF NOT EXISTS image_clusters(
            rel_path TEXT PRIMARY KEY,
            label    INTEGER NOT NULL,
            dist     REAL,
            updated  REAL)
    """, kind="cache")
    host.add_table("""
        CREATE TABLE IF NOT EXISTS image_cluster_meta(
            label     INTEGER PRIMARY KEY,
            size      INTEGER NOT NULL,
            centroid  BLOB    NOT NULL,
            dim       INTEGER NOT NULL,
            radius    REAL,
            spread    REAL,
            suggested TEXT,
            updated   REAL)
    """, kind="cache")

    # -- which embedder: the 'embed' capability's pick in the Models tab ------
    _CNN_ARCHS = ["efficientnet_b0", "efficientnet_b1", "efficientnet_b2", "mobilenet_v3"]

    def _cnn_choice():
        v = host.model_variant("embed")
        return v.get("size") if v.get("size") in _CNN_ARCHS else "efficientnet_b0"

    def _embed_provider():
        return host.broker.selected_id("embed")

    # -- the picked embedder, via the broker -------------------------------
    # This module never names a model. The broker hands back the provider the
    # user picked under Models -> Embeddings; the handle embeds an image, and a
    # provider that can ALSO embed text (a multimodal endpoint) exposes
    # handle.model.embed_text, which is what text search needs. handle.model.space
    # names the vector space (rows are tagged with it so a model switch is
    # detected); providers that don't declare one get "<provider>:<size>".
    def _handle():
        """! @brief Bound embed handle for the current pick; raises RuntimeError with
        the broker's reason when the pick isn't usable."""
        try:
            return host.request_model("embed")
        except NoProviderError as e:
            raise RuntimeError(str(e))

    def _try_handle(role="fg"):
        try:
            h = _handle() if role == "fg" else host.request_model("embed", role)
        except (RuntimeError, NoProviderError):
            return None
        _remember("embed", h, role)
        return h

    _last_tag = {}          # role -> the space last embedded into (progress reads it)

    # -- answers that must not load a model ---------------------------------
    # Status probes, the Books shelf and the library pipeline ask "which space?",
    # "can it search by text?", "is a text model set up?". Loading the model to
    # answer meant opening the app (or a background library pass) downloaded and
    # started models nobody asked for. These read the loaded model when there is
    # one (broker.peek), else what it said last time (embed_spaces), else the
    # pick's name; only real work (embedding, searching) loads.
    _noted = {}             # pick key -> (space, text) already written to embed_spaces

    def _pick_key(cap, role="fg"):
        pid = host.broker.selected_id(cap, role)
        if not pid:
            return ""
        v = host.model_variant(cap, role)
        return f"{cap}|{pid}|{v.get('size') or ''}|{v.get('type') or ''}"

    def _remember(cap, handle, role="fg"):
        """! @brief Note what a loaded handle says about itself (space, text search)."""
        model = getattr(handle, "model", None)
        space = getattr(model, "space", None)
        key = _pick_key(cap, role)
        if not key or handle is None:
            return
        text = 1 if callable(getattr(model, "embed_text", None)) else 0
        if _noted.get(key) == (str(space or ""), text):
            return                                 # nothing new: no write per embed call
        _noted[key] = (str(space or ""), text)
        try:
            db = host.db()
            db.execute("INSERT OR REPLACE INTO embed_spaces(pick, space, text, updated) VALUES (?,?,?,?)",
                       (key, str(space or ""), text, time.time()))
            db.commit()
        except Exception:
            pass

    def _recalled(cap, role="fg"):
        """! @brief (space, text) noted for the current pick, or None."""
        key = _pick_key(cap, role)
        if not key:
            return None
        try:
            r = host.db().execute("SELECT space, text FROM embed_spaces WHERE pick=?", (key,)).fetchone()
        except Exception:
            return None
        return (r["space"], bool(r["text"])) if r else None

    def _would_serve(cap, role="fg"):
        """! @brief A model is picked (or defaulted) and installed: it would load on use."""
        p = host.broker.provider_for(cap, role)
        try:
            return p is not None and bool(p.available())
        except Exception:
            return False

    def _peek(cap, role="fg"):
        """! @brief The picked model's handle only when it is already loaded."""
        h = host.broker.peek(cap, role)
        if h is not None:
            _remember(cap, h, role)
        return h

    def _embed_tag(handle=None, role="fg", quick=False):
        """! @brief The image vector space of the pick. quick=True never loads a model."""
        if handle is None:
            handle = _peek("embed", role) if quick else _try_handle(role)
        space = getattr(getattr(handle, "model", None), "space", None)
        if space:
            _last_tag[role] = str(space)          # what the progress readout counts
            return str(space)
        if quick:
            got = _recalled("embed", role)
            if got and got[0]:
                return got[0]
        pid = host.broker.selected_id("embed", role)
        return f"{pid}:{host.model_variant('embed', role).get('size') or ''}"

    def _text_embedder(handle=None):
        """! @brief embed_text(text) -> vector of the picked provider, or None if it
        can't embed text."""
        handle = handle or _try_handle()
        fn = getattr(getattr(handle, "model", None), "embed_text", None)
        return fn if callable(fn) else None

    def _text_search_enabled():
        return _text_embedder() is not None

    def _can_text(cap):
        """! @brief Can the pick of `cap` embed text? Answered without loading it: exact
        when it is loaded, else what it said when last loaded, else (never loaded yet)
        yes when it is set up - a search loads it on demand and reports a model that
        turns out to have no text side."""
        h = _peek(cap)
        if h is not None:
            return callable(getattr(getattr(h, "model", None), "embed_text", None))
        if not _would_serve(cap):
            return False
        got = _recalled(cap)
        return got[1] if got else True

    def _text_search_quick():
        return _can_text("embed")

    ## @brief -- the text and audio picks (Models -> Text embedding / Audio embedding) -
    # Same pattern as the image pick: this module never names a model. The
    # text pick embeds passages (books, notes) in its own space; the audio pick
    # embeds tracks (music module) and, when the model has a joint text space
    # (CLAP, MuQ-MuLan), exposes .embed_text for "sem:" over music.
    def _cap_handle(cap):
        try:
            return host.request_model(cap)
        except NoProviderError as e:
            raise RuntimeError(str(e))

    def _try_cap(cap):
        try:
            h = _cap_handle(cap)
        except RuntimeError:
            return None
        _remember(cap, h)
        return h

    def _cap_space(cap, handle=None, quick=False):
        """! @brief The vector space of a pick. quick=True never loads a model."""
        if handle is None:
            handle = _peek(cap) if quick else _try_cap(cap)
        space = getattr(getattr(handle, "model", None), "space", None)
        if space:
            return str(space)
        if quick:
            got = _recalled(cap)
            if got and got[0]:
                return got[0]
        pid = host.broker.selected_id(cap)
        return f"{pid}:{host.model_variant(cap).get('size') or ''}" if pid else ""

    def _text_doc_embedder():
        """! @brief embed(text) -> vector of the picked TEXT provider, or None."""
        h = _try_cap("embed.text")
        return h if h is not None else None

    def _text_query_embedder():
        h = _try_cap("embed.text")
        if h is None:
            return None
        fn = getattr(getattr(h, "model", None), "embed_query", None)
        return fn if callable(fn) else h

    def _audio_embedder():
        """! @brief embed(abs_path) -> vector of the picked AUDIO provider, or None."""
        return _try_cap("embed.audio")

    def _audio_text_embedder():
        h = _try_cap("embed.audio")
        fn = getattr(getattr(h, "model", None), "embed_text", None)
        return fn if callable(fn) else None

    def _audio_text_quick():
        return _can_text("embed.audio")

    def _why_no_text():
        return "" if _text_search_quick() else \
            "Text search unavailable."

    # -- core embedding functions -------------------------------------------
    def _normalise(v):
        n = np.linalg.norm(v)
        return v / n if n else v

    def _pack(vec):
        return np.ascontiguousarray(vec, np.float32).tobytes()

    def _unpack(blob, dim):
        return np.frombuffer(blob, np.float32, count=dim).copy()

    def _have_embedding(db, rel_path, model, mtime):
        row = db.execute(
            "SELECT mtime FROM image_embeddings WHERE rel_path=? AND model=?",
            (rel_path, model or "")).fetchone()
        if not row:
            return False
        return (mtime is None) or (row["mtime"] == mtime)

    def _flush_embeddings(db, rows):
        # Embeddings are DB-only (too big for a sidecar, invalidated by a model
        # change): the core write path with dont_write=True.
        for rel, dim, vec, model, mtime, updated in rows:
            host.update_file(rel, table="image_embeddings", key={"model": model}, dont_write=True,
                             set={"dim": dim, "vec": vec, "mtime": mtime, "updated": updated},
                             commit=False)
        db.commit()

    def _iter_embeddings_ordered(db, dim, batch=4096, model=None):
        """! @brief Rows of one model (the picked one by default) and of the requested
        dimension only: the library keeps every model's vectors side by side,
        and unpacking a 512-float blob as 768 floats raises."""
        # Keyset paging (rel_path > last) on idx_emb_model_path, not LIMIT/OFFSET: with
        # OFFSET every page re-sorted the space and held OFFSET+LIMIT rows (blobs and
        # all) in an in-memory sorter, so one scan of a 300k library was quadratic in
        # time and peaked near the size of every vector in it - per thread scanning.
        after = ""
        need = int(dim) * 4
        model = _embed_tag() if model is None else model
        while True:
            rows = db.execute(
                "SELECT rel_path, vec FROM image_embeddings WHERE model=? AND dim=? AND rel_path>? "
                "ORDER BY rel_path LIMIT ?", (model, dim, after, batch)).fetchall()
            if not rows:
                break
            after = rows[-1]["rel_path"]
            good = [r for r in rows if r["vec"] is not None and len(r["vec"]) == need]
            if len(good) != len(rows):
                host.logger.warning(f"embedding: skipping {len(rows) - len(good)} malformed vector blob(s)")
            if not good:
                continue
            yield [r["rel_path"] for r in good], np.stack([_unpack(r["vec"], dim) for r in good])

    def _embed_image(img_bgr, cnn_model=None):
        """! @brief One whole-image embedding using local CNN."""
        if img_bgr is None:
            return None
        try:
            emb = og._cnn_embed([img_bgr], cnn_model)
            if emb is not None:
                return _normalise(emb[0].astype(np.float32))
        except Exception:
            pass
        try:
            return _normalise(og._cv2_embed_one(img_bgr, None).astype(np.float32))
        except Exception:
            return None

    # -- model providers for the 'embed' capability -------------------------
    def _cnn_handle(arch):
        fn = lambda img, *a, **k: _embed_image(img, arch)
        fn.space = arch          # rows written by older versions are tagged by arch
        return fn
    host.provide_model(
        "embed", "cnn", label="Local CNN", family="torchvision", sizes=_CNN_ARCHS,
        loader=lambda: _cnn_handle(_cnn_choice()),
        transform=None,
        available=lambda: _HAVE_TORCH,
        reason="pip install torch torchvision", cost_mb=300)
    def _stage_embeddings_with(db, file_list, loader, embed_fn, model_tag,
                               mtime_of=None, force=False, progress=None,
                               should_stop=None):
        total = len(file_list)
        done = 0
        embedded = 0
        pending = []
        for rel_path in file_list:
            if should_stop and should_stop():
                break
            done += 1
            mt = mtime_of(rel_path) if mtime_of else None
            if not force and _have_embedding(db, rel_path, model_tag, mt):
                if progress and done % 50 == 0:
                    progress("embeddings", done, total, "cached")
                continue
            img = None
            try:
                img = loader(rel_path)
            except Exception:
                img = None
            vec = embed_fn(img) if img is not None else None
            if vec is not None:
                vec = _normalise(np.asarray(vec, np.float32))
                pending.append((rel_path, len(vec), _pack(vec), model_tag, mt, time.time()))
                embedded += 1
            if len(pending) >= 64:
                _flush_embeddings(db, pending)
                pending = []
            if progress:
                progress("embeddings", done, total, "embedding")
        if pending:
            _flush_embeddings(db, pending)
        return embedded

    def _img_loader(rel, cache=True):
        """! @param cache  False for library sweeps: each image is decoded once, so its
        full-res array must not be parked in the core decode cache."""
        fp, err = host.core.resolve_media(rel)
        if err:
            return None
        try:
            # core decoder: JXL too, unlike cv2.imread
            img = host.core.read_image(fp, cache=cache)
        except TypeError:                       # a core without the cache switch
            img = host.core.read_image(fp)
        return og.downscale_to_cap(host.core.to_bgr(img)) if img is not None else None

    def _img_mtime(rel):
        fp, err = host.core.resolve_media(rel)
        if err:
            return None
        try:
            return os.path.getmtime(fp)
        except Exception:
            return None

    def _run_embed(db, file_list, force=False):
        """! @brief Embed file_list with whatever the broker serves for 'embed'. Nothing
        here knows which model that is. Progress goes to the header status;
        a pick that isn't usable raises with the broker's reason, and a run
        where every image failed (unreadable files, endpoint down) raises too
        instead of finishing 'successfully' with nothing stored.
        Returns (embedded, provider_id)."""
        handle = _handle()
        pid, total = _embed_provider(), len(file_list)
        failed = {"load": 0, "embed": 0, "last": ""}
        host.set_status(f"[embed:{pid}] 0/{total}...")
        def _progress(_phase, done, tot, what):
            host.set_status(f"[embed:{pid}] {done}/{tot} {what}...")
        def _embed(img):
            try:
                v = handle(img)
            except Exception as e:                 # endpoint/model error: count, keep going
                failed["embed"] += 1; failed["last"] = str(e)[:200]
                return None
            if v is None:
                failed["embed"] += 1
            return v
        def _load(rel):
            img = _img_loader(rel, cache=False)
            if img is None:
                failed["load"] += 1
            return img
        n = _stage_embeddings_with(db, file_list, _load, _embed, _embed_tag(handle),
                                   mtime_of=_img_mtime, force=force, progress=_progress)
        summary = f"Embeddings ({pid}): {n} new, {total} checked"
        if failed["load"] or failed["embed"]:
            summary += f", {failed['load']} unreadable, {failed['embed']} failed"
            if failed["last"]:
                summary += f" ({failed['last']})"
        host.set_status(summary + ".")
        if n == 0 and (failed["load"] or failed["embed"]) and not any(
                _have_embedding(db, r, _embed_tag(handle), _img_mtime(r)) for r in file_list[:50]):
            raise RuntimeError(summary)
        return n, pid

    ## @brief Background sweep (Models -> Embeddings -> "Run in background"): every image
    # without a vector in the background model's space, one at a time.
    # The sweep walks the library once per pass with a cursor (rel_path order):
    # each claim reads on from where the last one stopped instead of rescanning
    # every already-embedded file from the top (quadratic over 300k images).
    _cursor = {"tag": None, "after": ""}

    def _bg_pending(db, n, skip=()):
        tag = _embed_tag(host.request_model("embed", role="bg"), role="bg")
        _last_tag["bg"] = tag
        if _cursor["tag"] != tag:                 # another model: a new pass
            _cursor.update(tag=tag, after="")
        sql = ("SELECT f.rel_path FROM files f LEFT JOIN image_embeddings e "
               "ON e.rel_path=f.rel_path AND e.model=? "
               "WHERE f.media_kind='image' AND e.rel_path IS NULL AND f.rel_path > ? ORDER BY f.rel_path")
        out = []
        for start in (_cursor["after"], ""):      # read on, then wrap once for what was passed over
            for r in db.execute(sql, (tag, start)):
                if r["rel_path"] not in skip and r["rel_path"] not in out:
                    out.append(r["rel_path"])
                    if len(out) >= n:
                        break
            if len(out) >= n or start == "":
                break
        _cursor["after"] = out[-1] if out else ""
        return out

    def _bg_run(rels, fps, handle):
        """! @brief One batch: decode in parallel (JXL decode is the slow part on CPU),
        embed in one forward pass when the model offers .batch, store once.
        Worker threads have no Flask app context, and core helpers answer errors with
        jsonify(): run under one so a bad file fails alone instead of the batch."""
        with host.app.app_context():
            return _bg_run_batch(rels, handle)

    ## @brief One decode pool for the life of the process. A fresh 8-thread pool per
    # 32-image batch gave every batch new threads (and new malloc arenas) to decode
    # full-res images in, so freed decode buffers were scattered over arenas the
    # allocator never returned to the OS: RSS climbed for as long as the sweep ran.
    _decode_pool = {"ex": None}
    _decode_pool_lock = threading.Lock()

    def _decoder():
        with _decode_pool_lock:
            if _decode_pool["ex"] is None:
                _decode_pool["ex"] = host.thread_manager.executor(8, "embed-decode")
            return _decode_pool["ex"]

    def _bg_run_batch(rels, handle):
        db = host.db()
        tag = _embed_tag(handle, role="bg")
        todo = [r for r in rels if not _have_embedding(db, r, tag, _img_mtime(r))]
        if not todo:
            return
        imgs = list(_decoder().map(_safe_load, todo))
        pairs = [(r, im) for r, im in zip(todo, imgs) if im is not None]
        failed = [r for r, im in zip(todo, imgs) if im is None]
        vecs = []
        if pairs:
            fn = getattr(handle, "batch", None)
            if callable(fn):
                try:
                    vecs = list(fn([im for _, im in pairs]))
                except Exception as e:
                    host.logger.warning(f"background embed: batch failed, one at a time ({e})")
                    vecs = []
            if len(vecs) != len(pairs):
                vecs = []
                for _, im in pairs:
                    try:
                        vecs.append(handle(im))
                    except Exception as e:
                        host.logger.warning(f"background embed: {e}")
                        vecs.append(None)
        rows = []
        for (r, _), v in zip(pairs, vecs):
            if v is None:
                failed.append(r)
                continue
            v = _normalise(np.asarray(v, np.float32))
            rows.append((r, len(v), _pack(v), tag, _img_mtime(r), time.time()))
        del pairs, imgs, vecs                     # the decoded images, before the DB write
        if rows:
            _flush_embeddings(db, rows)
        if failed:
            # only the failures are skipped for the session, not the whole batch
            raise _PartialFailure(failed, f"{len(failed)} of {len(todo)} images could not be "
                                          f"decoded or embedded (first: {failed[0]})")

    def _safe_load(rel):
        # decode threads are fresh threads: give them the app context the worker has
        try:
            with host.app.app_context():
                return _img_loader(rel, cache=False)
        except Exception:
            return None

    # progress: the Embeddings card in Settings > Models, like every background sweep
    host.add_background_sweep("embed", _bg_pending, _bg_run, batch=32,
                              progress=lambda db: {k: _embed_progress()[k] for k in ("done", "total")})

    ## @brief -- progress: how much of the library has a vector -----------------
    # Counted in the space the sweep fills (the background model when "Run in
    # background" is on, else the foreground pick). Cached briefly: it counts the
    # whole library and is polled by the side panel and the Models settings pane.
    _prog_cache = {"at": 0.0, "data": None}

    def _embed_progress():
        now = time.time()
        if _prog_cache["data"] is not None and now - _prog_cache["at"] < 8:
            return _prog_cache["data"]
        db = host.db()
        bg_on = "embed" in host.broker.background_capabilities()
        role = "bg" if bg_on else "fg"
        # never load a model to answer a progress poll (it could push the sweep's
        # model out of memory): use the space last embedded into, else the pick's name
        tag = _last_tag.get(role)
        if not tag:
            pid = host.broker.selected_id("embed", role)
            tag = f"{pid}:{host.model_variant('embed', role).get('size') or ''}"
        total = db.execute("SELECT COUNT(*) FROM files WHERE media_kind='image'").fetchone()[0]
        done = db.execute(
            "SELECT COUNT(*) FROM files f JOIN image_embeddings e "
            "ON e.rel_path=f.rel_path AND e.model=? WHERE f.media_kind='image'", (tag,)).fetchone()[0]
        d = {"done": done, "total": total, "left": max(0, total - done),
             "pct": (100.0 * done / total) if total else 100.0,
             "space": tag, "background": bg_on, "failed": host.sweep_failed("embed")}
        _prog_cache.update(at=now, data=d)
        return d

    @host.route("/api/embedding/progress", feature="tab.review")
    def embedding_progress():
        """! @brief {done, total, left, pct, space, background, failed} (side panel bar)."""
        return jsonify({"success": True, **_embed_progress()})


    def _stored_models(db):
        """! @brief [{model, count, dim}] for every embedding space the library holds."""
        return [{"model": r["model"], "count": r["c"], "dim": r["dim"]} for r in db.execute(
            "SELECT model, COUNT(*) c, MAX(dim) dim FROM image_embeddings GROUP BY model ORDER BY c DESC").fetchall()]

    def _embedding_count(db, model=None):
        model = _embed_tag(quick=True) if model is None else model
        return db.execute("SELECT COUNT(*) FROM image_embeddings WHERE model=?", (model,)).fetchone()[0]

    def _current_dim(db, model=None):
        model = _embed_tag(quick=True) if model is None else model
        r = db.execute("SELECT dim, COUNT(*) c FROM image_embeddings WHERE model=? GROUP BY dim "
                       "ORDER BY c DESC LIMIT 1", (model,)).fetchone()
        return (r["dim"], r["c"]) if r else (None, 0)

    def _cluster_count(db):
        row = db.execute(
            "SELECT COUNT(DISTINCT label) FROM image_clusters WHERE label>=0").fetchone()
        return row[0] if row else 0

    def _stage_cluster_images(db, eps=0.16, min_cluster=2, progress=None):
        # Cluster the dominant vector size; rows from another model's dimension
        # are ignored (the label stream must line up with the iterator's rows).
        dim, total = _current_dim(db)
        if not dim:
            return 0
        if total < min_cluster:
            host.update_file(table="image_clusters", where=("1=1", ()), remove=True, dont_write=True)
            return 0

        def _vec_batches():
            for _names, mat in _iter_embeddings_ordered(db, dim):
                yield mat

        def _prog(d, t, phase):
            if progress:
                progress("cluster_images", d, t, phase)

        labels = og.group_embeddings_streaming(
            _vec_batches, total=total, dim=dim, eps=eps,
            min_cluster=min_cluster, progress=_prog)

        if not np.any(np.asarray(labels) >= 0):
            labels = _bruteforce_cluster(db, dim, total, eps, min_cluster, _prog)

        host.update_file(table="image_clusters", where=("1=1", ()), remove=True, dont_write=True)
        gi = 0
        now = time.time()
        for names, _mat in _iter_embeddings_ordered(db, dim):
            rows = []
            for nm in names:
                if gi >= len(labels):
                    break
                rows.append((nm, int(labels[gi]), None, now))
                gi += 1
            for nm, lab, dist, upd in rows:
                host.update_file(nm, table="image_clusters", dont_write=True, commit=False,
                                 set={"label": lab, "dist": dist, "updated": upd})
            db.commit()
            if gi >= len(labels):
                break
        return len({int(x) for x in labels if x >= 0})

    def _bruteforce_cluster(db, dim, total, eps, min_cluster, prog=None):
        names, mats = [], []
        for nm, mat in _iter_embeddings_ordered(db, dim):
            names.extend(nm)
            mats.append(mat)
        if not mats:
            return np.full(total, -1, dtype=int)
        X = np.vstack(mats).astype(np.float32)
        n = X.shape[0]
        nrm = np.linalg.norm(X, axis=1, keepdims=True)
        nrm[nrm == 0] = 1.0
        X = X / nrm
        parent = np.arange(n)

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        BLK = 512
        for lo in range(0, n, BLK):
            hi = min(lo + BLK, n)
            dist = 1.0 - (X[lo:hi] @ X.T)
            for r in range(hi - lo):
                i = lo + r
                for j in np.nonzero(dist[r] <= eps)[0]:
                    if int(j) != i:
                        union(i, int(j))
            if prog:
                prog(hi, n, "linking")
        roots = np.array([find(i) for i in range(n)], dtype=int)

        counts = Counter(roots.tolist())
        keep = {root: idx for idx, (root, c) in enumerate(
            sorted(counts.items(), key=lambda kv: -kv[1])) if c >= min_cluster}
        return np.array([keep.get(int(r), -1) for r in roots], dtype=int)

    def _stage_build_heuristics(db, tag_of=None, margin=2.0, progress=None):
        dim, _n = _current_dim(db)
        if not dim:
            return []
        model = _embed_tag()

        labels = [r[0] for r in db.execute(
            "SELECT DISTINCT label FROM image_clusters WHERE label>=0 ORDER BY label")]
        db.execute("DELETE FROM image_cluster_meta")
        db.commit()

        summaries = []
        now = time.time()
        for idx, lab in enumerate(labels):
            members = db.execute(
                "SELECT ic.rel_path, ie.vec FROM image_clusters ic "
                "JOIN image_embeddings ie ON ie.rel_path=ic.rel_path AND ie.model=? "
                "WHERE ic.label=?", (model, lab)).fetchall()
            members = [m for m in members if len(m["vec"]) == dim * 4]
            if not members:
                continue
            mat = np.stack([_normalise(_unpack(m["vec"], dim)) for m in members])
            centroid = _normalise(mat.mean(axis=0))
            dists = 1.0 - mat @ centroid
            radius = float(dists.mean())
            spread = float(dists.std())

            suggested = ""
            if tag_of:
                c = Counter()
                for m in members:
                    for t in (tag_of(m["rel_path"]) or []):
                        t = t.lower().strip()
                        if t:
                            c[t] += 1
                if c:
                    suggested = c.most_common(1)[0][0]

            db.execute(
                "INSERT OR REPLACE INTO image_cluster_meta"
                "(label,size,centroid,dim,radius,spread,suggested,updated) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (int(lab), len(members), _pack(centroid), dim,
                 radius, spread, suggested, now))
            for d, m in zip(dists, members):
                host.update_file(table="image_clusters", where=("rel_path=?", (m["rel_path"],)),
                                 set={"dist": float(d)}, dont_write=True, commit=False)
            db.commit()
            summaries.append({"cluster": int(lab), "size": len(members),
                              "radius": round(radius, 4), "spread": round(spread, 4),
                              "suggested": suggested})
            if progress:
                progress("heuristics", idx + 1, len(labels), "fitting")
        summaries.sort(key=lambda r: -r["size"])
        return summaries

    def _load_heuristics(db):
        rows = db.execute(
            "SELECT label,size,centroid,dim,radius,spread,suggested "
            "FROM image_cluster_meta").fetchall()
        if not rows:
            return None
        dim = rows[0]["dim"]
        labels = np.array([r["label"] for r in rows], dtype=int)
        cents = np.stack([_unpack(r["centroid"], dim) for r in rows])
        radii = np.array([r["radius"] for r in rows], dtype=np.float32)
        spreads = np.array([r["spread"] for r in rows], dtype=np.float32)
        meta = {int(r["label"]): {"size": r["size"], "suggested": r["suggested"]}
                for r in rows}
        return {"labels": labels, "centroids": cents, "radii": radii,
                "spreads": spreads, "meta": meta, "dim": dim}

    def _classify_vector(heur, vec, margin=2.0):
        if heur is None or vec is None:
            return {"label": -1, "dist": None, "residual": None, "belongs": False}
        v = _normalise(np.asarray(vec, np.float32))
        dists = 1.0 - heur["centroids"] @ v
        j = int(np.argmin(dists))
        d = float(dists[j])
        r = float(heur["radii"][j])
        s = float(heur["spreads"][j])
        return {"label": int(heur["labels"][j]), "dist": d,
                "residual": d - r, "belongs": bool(d <= r + margin * s)}

    def _search_by_vector(db, query_vec, top_k=60):
        # Compare against vectors of the QUERY's size; anything embedded by a
        # model with another dimension is simply not searchable until re-embedded.
        q = _normalise(np.asarray(query_vec, np.float32).ravel())
        dim = int(q.shape[0])
        if not db.execute("SELECT 1 FROM image_embeddings WHERE model=? AND dim=? LIMIT 1",
                          (_embed_tag(), dim)).fetchone():
            return []
        best_names, best_scores = [], np.empty(0, np.float32)
        for names, mat in _iter_embeddings_ordered(db, dim):
            sims = mat @ q
            for nm, sc in zip(names, sims):
                best_names.append(nm)
            best_scores = np.concatenate([best_scores, sims])
        if not best_names:
            return []
        order = np.argsort(-best_scores)[:top_k]
        return [(best_names[i], float(best_scores[i])) for i in order]

    def _search_by_image(db, img_bgr, top_k=60):
        v = _handle()(img_bgr)
        if v is None:
            return []
        return _search_by_vector(db, _normalise(np.asarray(v, np.float32)), top_k=top_k)

    def _parse_semantic(query):
        """! @brief 'woman on a beach -child -dog' -> ('woman on a beach', ['child', 'dog']).
        A leading '-' on a word makes it a negative term; everything else is
        the positive query, kept together as one phrase."""
        pos, neg = [], []
        for w in query.split():
            if w.startswith("-") and len(w) > 1:
                neg.append(w[1:])
            else:
                pos.append(w)
        return " ".join(pos).strip(), neg

    def _semantic_list(query, offset, limit, folder='', album=''):
        db = host.db()
        if _embedding_count(db) == 0:
            others = [m["model"] for m in _stored_models(db)]
            return [], 0, (f"No embeddings for the current model '{_embed_tag()}' - generate them "
                           "(Settings → Models → Embeddings)."
                           + (f" Stored spaces: {', '.join(others)}." if others else ""))
        embed_text = _text_embedder()
        if embed_text is None:
            return [], 0, ("Text search needs an embedding model that embeds text too "
                           "(Settings → Models → Embeddings).")
        pos_text, neg_texts = _parse_semantic(query)
        if not pos_text:
            return [], 0, "Semantic search needs at least one positive term."
        qv = embed_text(pos_text)
        if qv is None:
            return [], 0, "Failed to embed query."
        negs = [v for v in (embed_text(t) for t in neg_texts) if v is not None]

        hits = _score_library(db, qv, negs)
        if not hits:
            return [], 0, "No matches."
        hits = _relevance_cut(hits)

        # Scope (folder / album) and the requester's visibility filter the
        # ranked list - the same WHERE the grid uses; ranking order is kept.
        where_sql, vparams, _t, _s = host.core.files_where("", folder, album)
        if where_sql:
            names = [n for n, _ in hits]
            allowed = set()
            for i in range(0, len(names), 500):
                chunk = names[i:i + 500]
                allowed.update(r[0] for r in db.execute(
                    f"SELECT rel_path FROM files{where_sql} AND rel_path IN ("
                    + ",".join("?" * len(chunk)) + ")", [*vparams, *chunk]))
            hits = [h for h in hits if h[0] in allowed]

        total = len(hits)
        page = hits[offset:offset + limit]
        if not page:
            return [], total, None
        return _entries_for(db, page), total, None

    def _entries_for(db, hits):
        """! @brief Gallery entries (score order, best first) for [(rel_path, score)]."""
        names = [n for n, _ in hits]
        if not names:
            return []
        rows = {r["rel_path"]: r for r in db.execute(
            "SELECT rel_path, width, height FROM files WHERE rel_path IN ("
            + ",".join("?" * len(names)) + ")", names).fetchall()}
        entries = []
        for n, sc in hits:
            r = rows.get(n)
            if r is None:
                continue                          # vector for a file no longer indexed
            # tags: the tagging enricher; the description: the metadata enricher
            entries.append({"kind": "image", "filename": n,
                            "width": r["width"] or 0, "height": r["height"] or 0,
                            "score": round(sc, 4)})
        host.enrich_file_rows(db, entries)
        return entries

    def _score_arrays(db, qv, negs=()):
        """! @brief Every embedded file of the picked model scored against a text query.
        score = cos(query) - w * max cos(negatives): an image that matches a negative
        term strongly is pushed down, one that doesn't is left alone.
        @return (names list, float32 score array), unordered."""
        q = _normalise(np.asarray(qv, np.float32).ravel())
        dim = int(q.shape[0])
        ns = [_normalise(np.asarray(v, np.float32).ravel()) for v in negs]
        ns = [v for v in ns if v.shape[0] == dim]
        w = float(host.config.get("semantic_negative_weight") or 0.7)
        names, scores = [], []
        for nm, mat in _iter_embeddings_ordered(db, dim):
            s_ = mat @ q
            if ns:
                s_ = s_ - w * np.max(np.stack([mat @ v for v in ns]), axis=0)
            names.extend(nm)
            scores.append(s_)
        return names, (np.concatenate(scores) if scores else np.empty(0, np.float32))

    def _score_library(db, qv, negs=(), top_k=5000):
        """! @brief [(rel_path, score)] best first (see _score_arrays)."""
        names, sc = _score_arrays(db, qv, negs)
        if not names:
            return []
        order = np.argsort(-sc)[:top_k]
        return [(names[i], float(sc[i])) for i in order]

    def _relevance_cut(hits):
        """! @brief Drop the long tail. Text->image cosine scores are low and compressed
        (a clear match ~0.4, unrelated ~0.1 for most models), so an absolute
        threshold doesn't carry between models; keep what scores within a
        fraction of the best hit, plus an optional absolute floor."""
        if not hits:
            return hits
        top = hits[0][1]
        ratio = float(host.config.get("semantic_relative_cutoff") or 0)
        floor = float(host.config.get("semantic_min_score") or 0)
        cut = max(floor, top * ratio) if top > 0 else floor
        kept = [h for h in hits if h[1] >= cut]
        return kept or hits[:1]

    # -- about:<text> - a semantic FILTER (no ranking) ------------------------
    # sem: / ~ rank the whole library by similarity, so the result has its own
    # order and can't compose with sort:, the timeline or select-all. about:
    # is an ordinary search token instead: it keeps the files whose similarity
    # to the text clears a threshold and leaves the order to the normal sort.
    # The kept set is computed once per (text, model, settings, library state)
    # and cached in memory (LRU), so paging, counts and the timeline's many
    # bucket queries reuse it. The library state is stored WITH the entry, not in
    # its key: while the background sweep runs every batch changes it, and as part
    # of the key each change added a new entry (each holding up to the whole
    # library's rel_paths) beside the stale ones instead of replacing them.
    _ABOUT_CACHE_SIZE = 32
    _about_cache = OrderedDict()
    _about_lock = threading.Lock()

    def _about_text(value):
        """! @brief The token value to query text: words joined by '_' or '+' (a search
        token can't hold a space), '-word' a negative term."""
        return " ".join(value.replace("+", " ").replace("_", " ").split())

    def _filter_cut(scores):
        """! @brief The score a file needs to pass the about: filter.
        A positive semantic_filter_threshold is an absolute cosine floor. 0 = auto,
        from this query's score distribution over the picked model's vectors: within
        semantic_relative_cutoff of the best hit (as sem: keeps), at least one
        standard deviation above the mean (text->image cosines are compressed and
        model-specific, so a fixed number doesn't carry), and semantic_min_score."""
        thr = float(host.config.get("semantic_filter_threshold") or 0)
        if thr > 0:
            return thr
        top = float(scores.max())
        cut = max(float(host.config.get("semantic_min_score") or 0),
                  float(scores.mean() + scores.std()))
        ratio = float(host.config.get("semantic_relative_cutoff") or 0)
        if top > 0 and ratio:
            cut = max(cut, top * ratio)
        return min(cut, top)                  # the best hit always passes

    def _semantic_filter(text):
        """! @brief rel_paths whose similarity to `text` clears the about: threshold.
        @return (sorted list of rel_paths, error or None); cached per query."""
        pos_text, neg_texts = _parse_semantic(text)
        if not pos_text:
            return [], "about: needs at least one positive term."
        db = host.db()
        model = _embed_tag()
        n, last = db.execute("SELECT COUNT(*), MAX(updated) FROM image_embeddings WHERE model=?",
                             (model,)).fetchone()
        if not n:
            return [], f"No embeddings for the current model '{model}'."
        key = (pos_text, tuple(neg_texts), model,
               *(host.config.get(k) for k in ("semantic_filter_threshold", "semantic_filter_top",
                                              "semantic_relative_cutoff", "semantic_min_score",
                                              "semantic_negative_weight")))
        version = (n, last)
        with _about_lock:
            hit = _about_cache.get(key)
            if hit is not None and hit[0] == version:
                _about_cache.move_to_end(key)
                return hit[1], None
            if hit is not None:
                del _about_cache[key]            # stale: drop it now, not after 32 more
        embed_text = _text_embedder()
        if embed_text is None:
            return [], "The picked embedding model can't embed text."
        qv = embed_text(pos_text)
        if qv is None:
            return [], "Failed to embed query."
        negs = [v for v in (embed_text(t) for t in neg_texts) if v is not None]
        names, sc = _score_arrays(db, qv, negs)
        kept = []
        if names:
            idx = np.nonzero(sc >= _filter_cut(sc))[0]
            cap = int(host.config.get("semantic_filter_top") or 0)
            if cap and len(idx) > cap:
                idx = idx[np.argsort(-sc[idx])[:cap]]
            kept = sorted(names[i] for i in idx)
        with _about_lock:
            _about_cache[key] = (version, kept)
            _about_cache.move_to_end(key)
            while len(_about_cache) > _ABOUT_CACHE_SIZE:
                _about_cache.popitem(last=False)
        return kept, None

    def _about_token(negate):
        """! @brief The search-type handler for about: (or -about: when negate)."""
        def handler(_tok, value):
            kept, err = _semantic_filter(_about_text(value))
            if err:
                host.logger.info(f"about: {err}")
            if not kept:
                return ("1", []) if negate else ("0", [])
            # one JSON parameter, not one per file: no SQLite variable limit
            return (f"rel_path {'NOT ' if negate else ''}IN (SELECT value FROM json_each(?))",
                    [json.dumps(kept)])
        return handler
    host.register_search_type("about:", _about_token(False),
                              help="about:red_car - files similar to the text, words joined by _ "
                                   "(a filter, not a ranking: combines with other tokens and sort:); "
                                   "about:man_-woman excludes a term; -about: negates")
    host.register_search_type("-about:", _about_token(True))
    host.search_help.pop("-about:", None)

    # -- API endpoints ------------------------------------------------------
    @host.route("/api/embedding/status", feature="tab.review")
    def embedding_status():
        db = host.db()
        models = _stored_models(db)
        cur = _embedding_count(db)
        return jsonify({
            "provider": _embed_provider(),
            "space": _embed_tag(quick=True),
            "text_search": _text_search_quick(),
            "note": _why_no_text(),
            "stored_model": _embed_tag(quick=True) if cur else (models[0]["model"] if models else None),
            "stored_models": models,               # every space kept; switch back any time
            "stored_matches": cur > 0,
            "total": cur,
            "images": db.execute("SELECT COUNT(*) FROM files WHERE media_kind='image'").fetchone()[0],
            "background": "embed" in host.broker.background_capabilities(),
            "text_provider": host.broker.selected_id("embed.text"),
            "text_space": _cap_space("embed.text", quick=True),
            "text_ready": _would_serve("embed.text"),
            "audio_provider": host.broker.selected_id("embed.audio"),
            "audio_space": _cap_space("embed.audio", quick=True),
            "audio_ready": _would_serve("embed.audio"),
            "audio_text_search": _audio_text_quick(),
        })

    # Backward-compatible endpoints (matching original manager.py API)
    @host.route("/api/embed_status", feature="tab.review")
    def embed_status():
        """! @brief Status probe for the Review-tab button."""
        db = host.db()
        models = _stored_models(db)
        cur = _embedding_count(db)
        return jsonify({
            "provider": _embed_provider(),
            "space": _embed_tag(quick=True),
            "text_search": _text_search_quick(),
            "note": _why_no_text(),
            "stored_model": _embed_tag(quick=True) if cur else (models[0]["model"] if models else None),
            "stored_models": models,               # every space kept; switch back any time
            "stored_matches": cur > 0,
            "total": cur,
            "images": db.execute("SELECT COUNT(*) FROM files WHERE media_kind='image'").fetchone()[0],
            "background": "embed" in host.broker.background_capabilities(),
            "text_provider": host.broker.selected_id("embed.text"),
            "text_space": _cap_space("embed.text", quick=True),
            "text_ready": _would_serve("embed.text"),
            "audio_provider": host.broker.selected_id("embed.audio"),
            "audio_space": _cap_space("embed.audio", quick=True),
            "audio_ready": _would_serve("embed.audio"),
            "audio_text_search": _audio_text_quick(),
        })

    @host.route("/api/library_embed", methods=["POST"], feature="tab.review", level="write")
    def library_embed():
        """! @brief Generate (or regenerate) library embeddings for the Review tab.
        Matches the original manager.py API signature."""
        body = request.json or {}
        db = host.db()
        force = bool(body.get("force"))
        sel = body.get("files") or None

        if sel:
            eligible = set(r[0] for r in db.execute(
                "SELECT rel_path FROM files WHERE media_kind='image'").fetchall())
            file_list = [f for f in sel if f in eligible]
        else:
            file_list = [r[0] for r in db.execute(
                "SELECT rel_path FROM files WHERE media_kind='image' ORDER BY rel_path").fetchall()]
        if not file_list:
            return jsonify({"success": False, "error": tr("msg.no_eligible_images_found")})

        try:
            n, backend = _run_embed(db, file_list, force=force)
        except Exception as e:
            host.set_status(f"Embeddings failed: {e}")
            return jsonify({"success": False, "error": str(e)})

        total = _embedding_count(db)
        return jsonify({"success": True, "embedded_now": n,
                        "total_embeddings": total, "backend": backend,
                        "scope": "selected" if sel else "library",
                        "text_search": _text_search_quick(), "note": _why_no_text()})

    @host.route("/api/embedding/generate", methods=["POST"], feature="tab.review", level="write")
    def embedding_generate():
        body = request.json or {}
        force = bool(body.get("force"))
        sel = body.get("filenames") or []
        db = host.db()

        file_list = sel if sel else [r[0] for r in db.execute(
            "SELECT rel_path FROM files WHERE media_kind='image' ORDER BY rel_path").fetchall()]

        try:
            n, backend = _run_embed(db, file_list, force=force)
        except Exception as e:
            host.set_status(f"Embeddings failed: {e}")
            return jsonify({"success": False, "error": str(e)})

        total = _embedding_count(db)
        return jsonify({"success": True, "embedded_now": n,
                        "total_embeddings": total, "backend": backend,
                        "scope": "selected" if sel else "library",
                        "text_search": _text_search_quick(), "note": _why_no_text()})

    @host.route("/api/embedding/bulk", methods=["POST"], feature="tab.review", level="write")
    def embedding_bulk():
        """! @brief Bulk embed selected images. Called from gallery bulk actions."""
        body = request.json or {}
        filenames = body.get("filenames") or []
        if not filenames:
            return jsonify({"success": False, "error": tr("msg.no_filenames_provided")})
        db = host.db()

        try:
            n, backend = _run_embed(db, filenames, force=True)
        except Exception as e:
            host.set_status(f"Embeddings failed: {e}")
            return jsonify({"success": False, "error": str(e)})

        total = _embedding_count(db)
        text_search = _text_search_quick()
        msg = tr("msg.embedded", backend=backend, n=n, total=total,
                 ts=tr("msg.ts_enabled") if text_search else "")
        note = _why_no_text()
        return jsonify({"success": True, "embedded_now": n,
                        "total_embeddings": total, "backend": backend,
                        "text_search": text_search, "note": note,
                        "message": msg + (" " + note if note else "")})

    @host.route("/api/embedding/cluster", methods=["POST"], feature="tab.review", level="write")
    def embedding_cluster():
        body = request.json or {}
        eps = float(body.get("eps", 0.16))
        min_cluster = int(body.get("min_cluster", 2))
        db = host.db()
        if _embedding_count(db) == 0:
            return jsonify({"success": False,
                            "error": tr("msg.no_image_embeddings_yet_run_generate_fir")})
        n = _stage_cluster_images(db, eps=eps, min_cluster=min_cluster)
        return jsonify({"success": True, "clusters": n,
                        "embeddings": _embedding_count(db)})

    @host.route("/api/embedding/heuristics", methods=["POST"], feature="tab.review", level="write")
    def embedding_heuristics():
        body = request.json or {}
        margin = float(body.get("margin", 2.0))
        db = host.db()

        api = host.feature_api("tagging")

        def tag_of(rel):
            """! @brief A file's confirmed tags, read as the requester (tagging feature)."""
            try:
                return [t["tag"] for t in api.get(rel) if t.get("confirmed")]
            except PermissionError:
                return []

        # each cluster's most common tag; none while tagging is off
        summaries = _stage_build_heuristics(db, tag_of=tag_of if api is not None else None, margin=margin)
        return jsonify({"success": True, "clusters": summaries})

    @host.route("/api/embedding/search", methods=["POST"], feature="tab.review")
    def embedding_search():
        body = request.json or {}
        query = (body.get("q") or "").strip()
        top_k = min(200, int(body.get("top_k", 60)))
        if not query:
            return jsonify({"success": False, "error": tr("msg.empty_query")})
        db = host.db()
        if _embedding_count(db) == 0:
            return jsonify({"success": False, "error": tr("msg.no_embeddings_generate_first")})
        embed_text = _text_embedder()
        if embed_text is None:
            return jsonify({"success": False,
                            "error": tr("msg.the_picked_embedding_model_can_t_embed_t")})
        qv = embed_text(query)
        if qv is None:
            return jsonify({"success": False, "error": tr("msg.failed_to_embed_query")})
        hits = _search_by_vector(db, qv, top_k=top_k)
        return jsonify({"success": True, "results": [
            {"filename": n, "score": round(s, 4)} for n, s in hits
        ]})

    def _uploaded_image(storage):
        """! @brief Decode an uploaded picture (werkzeug FileStorage) with the core
        decoder, through a temporary file so every stored format (JXL, HEIF, a video's
        poster frame) works. @return BGR image or None."""
        suffix = os.path.splitext(storage.filename or "")[1].lower()[:10] or ".png"
        fd, tmp = tempfile.mkstemp(prefix="cim_imgsearch_", suffix=suffix)
        try:
            with os.fdopen(fd, "wb") as fh:
                storage.save(fh)
            img = host.core.read_image(tmp)
            return og.downscale_to_cap(host.core.to_bgr(img)) if img is not None else None
        except Exception as e:
            host.logger.warning(f"image search: could not decode upload: {e}")
            return None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _visible_hits(db, hits):
        """! @brief Drop hits the requester may not see (the grid's access WHERE); order kept."""
        where_sql, vparams, _t, _s = host.core.files_where("", "", "")
        if not where_sql or not hits:
            return hits
        names = [n for n, _ in hits]
        allowed = set()
        for i in range(0, len(names), 500):
            chunk = names[i:i + 500]
            allowed.update(r[0] for r in db.execute(
                f"SELECT rel_path FROM files{where_sql} AND rel_path IN ("
                + ",".join("?" * len(chunk)) + ")", [*vparams, *chunk]))
        return [h for h in hits if h[0] in allowed]

    @host.route("/api/embedding/search_image", methods=["POST"], feature="tab.review")
    def embedding_search_image():
        """! @brief Rank the library against a picture: a library file (JSON
        {filename, top_k}) or an uploaded one (multipart `file`, optional `top_k`).
        @return {success, results: [{filename, score}], files: gallery entries}."""
        up = request.files.get("file")
        src = request.form if up else (request.get_json(silent=True) or {})
        try:
            top_k = max(1, min(200, int(src.get("top_k", 60))))
        except (TypeError, ValueError):
            top_k = 60
        if up:
            img = _uploaded_image(up)
        else:
            filename = src.get("filename", "")
            if not filename:
                return jsonify({"success": False, "error": tr("msg.filename_or_file_required")})
            fp, err = host.core.resolve_media(filename)
            if err:
                return err
            img = _img_loader(filename)
        if img is None:
            return jsonify({"success": False, "error": tr("msg.could_not_read_image")}), 400
        db = host.db()
        try:
            hits = _visible_hits(db, _search_by_image(db, img, top_k=top_k))
        except RuntimeError as e:
            return jsonify({"success": False, "error": str(e)})
        if not hits and _embedding_count(db) == 0:
            return jsonify({"success": False, "error": tr("msg.no_embeddings_generate_first")})
        note = tr("ui.is.matches", n=len(hits)) if hits else tr("ui.is.no_matches")
        return jsonify({"success": True, "message": note, "results": [
            {"filename": n, "score": round(s, 4)} for n, s in hits
        ], "files": _entries_for(db, hits)})

    # kind -> fn(rel_path, top_k) -> (hits [(name, score)], entries, error). The
    # music module registers "audio"; images/videos are served here.
    _similar_finders = {}

    def register_similar_finder(kind, fn):
        _similar_finders[kind] = fn

    def _similar_images(filename, top_k):
        img = _img_loader(filename)
        if img is None:
            return [], [], "could not read image"
        db = host.db()
        try:
            hits = _search_by_image(db, img, top_k=top_k)
        except RuntimeError as e:
            return [], [], str(e)
        hits = [h for h in hits if h[0] != filename]
        return hits, _entries_for(db, hits), None

    @host.route("/api/embedding/similar", methods=["POST"], feature="tab.review")
    def embedding_similar():
        """! @brief Similar items to one file, whatever it is: the editor's Similar
        button. Images/videos rank the image space; other media kinds go to
        the module that owns them (audio -> music)."""
        body = request.json or {}
        filename = body.get("filename", "")
        top_k = min(200, int(body.get("top_k", 60)))
        if not filename:
            return jsonify({"success": False, "error": tr("msg.filename_required")})
        fp, err = host.core.resolve_media(filename)
        if err:
            return err
        kind = host.media.kind(filename)
        finder = _similar_finders.get(kind) if kind not in ("image", "video") else None
        if finder is not None:
            hits, entries, err = finder(filename, top_k)
        else:
            hits, entries, err = _similar_images(filename, top_k)
        if err:
            return jsonify({"success": False, "error": err, "kind": kind})
        return jsonify({"success": True, "kind": kind,
                        "results": [{"filename": n, "score": round(s, 4)} for n, s in hits],
                        "files": entries,
                        "message": tr("msg.similar_n", n=len(entries)) if entries
                        else tr("msg.similar_none")})

    # the buttons, declared so every front end draws them (texts: buttons.<id> in locales/)
    # an action on a selection (the actions module's picker): the handler reads the request's
    # filenames, which the actions route carries
    host.register_action("embed", "Embed for search", group="analysis", bulk=lambda body: embedding_bulk(),
                         single=False, feature="tab.review", bulk_on_done="reload", busy="Embedding...",
                         title="Generate/regenerate embeddings for every selected image "
                               "(OAI endpoint if configured, else local)")
    host.add_button("gallery_tools", "search_image", tr("ui.is.btn"), url="/api/embedding/search_image",
                    needs="upload", on_done="show_files", feature="tab.review", level="read", web=False,
                    variant="neutral", busy=tr("ui.is.searching"))

    def switch(body):
        """! @brief The semantic search of the box in its other form: sem: ranks, about: filters."""
        q = str(body.get("q") or "").strip()
        ranked = re.match(r"(?:sem:|~)\s*(.+)$", q, re.I)
        kept = re.search(r"(?:^|\s)about:(\S+)", q, re.I)
        if not ranked and not kept:
            return {"success": False, "error": tr("ui.sem.type_first")}
        return {"success": True, "query": "about:" + "_".join(ranked[1].split()) if ranked
                else "sem:" + re.sub(r"[_+]", " ", kept[1]).strip()}
    host.add_button("gallery_tools", "semantic_switch", tr("ui.sem.switch"), run=switch, needs=None, feature="tab.gallery",
                    level="read", web=False, variant="neutral", title=tr("ui.sem.switch_tip"))
    # images rank the image space, other kinds go to the module that owns them
    host.add_button("editor_actions", "similar", "Similar", url="/api/embedding/similar",
                    needs="file", on_done="show_files", feature="tab.review", level="read",
                    title="Find similar images (needs embeddings)")

    def _file_deleted(rel_path):
        for tbl in ("image_embeddings", "image_clusters"):
            host.update_file(rel_path, table=tbl, remove=True, dont_write=True)
    host.on("file.deleted", _file_deleted)
    host.logger.info("embedding module: embeddings + clustering + semantic search registered")

    # -- services -----------------------------------------------------------
    # Provide embedding functions for other modules
    _iter_embeddings_ordered.current_tag = _embed_tag       # trainer: which space to sample from
    host.provide_service("embedding", {
        "embed_image": lambda img: _handle()(img),      # whatever Models -> Embeddings picked
        "search_by_vector": _search_by_vector,
        "search_by_image": _search_by_image,
        "stage_embeddings_with": _stage_embeddings_with,
        "run_embed": _run_embed,
        "stage_cluster_images": _stage_cluster_images,
        "stage_build_heuristics": _stage_build_heuristics,
        "load_heuristics": _load_heuristics,
        "classify_vector": _classify_vector,
        "embedding_count": _embedding_count,
        "cluster_count": _cluster_count,
        "stored_models": _stored_models,
        "embedding_model_tag": lambda db: _embed_tag(quick=True) if _embedding_count(db) else None,
        "embed_tag": _embed_tag,
        "text_embed_enabled": _text_search_enabled,
        "embed_text": lambda text: (lambda f: f(text) if f else None)(_text_embedder()),
        "semantic_list": _semantic_list,
        "semantic_filter": _semantic_filter,
        "entries_for": _entries_for,
        "register_similar_finder": register_similar_finder,
        # text pick (embed.text capability): passages / queries, own space
        "text_doc_enabled": lambda: _text_doc_embedder() is not None,
        # set up and would load on use - for status, never loads
        "text_doc_available": lambda: _would_serve("embed.text"),
        "text_space": lambda: _cap_space("embed.text"),
        "embed_doc": lambda text: (lambda f: f(text) if f else None)(_text_doc_embedder()),
        "embed_query": lambda text: (lambda f: f(text) if f else None)(_text_query_embedder()),
        # audio pick (embed.audio capability): tracks, and text into that space
        "audio_enabled": lambda: _audio_embedder() is not None,
        "audio_space": lambda: _cap_space("embed.audio"),
        "audio_text_enabled": lambda: _audio_text_embedder() is not None,
        # never load a model (status): what a loaded / last loaded pick said about itself
        "peek_space": lambda cap: (lambda h: str(getattr(getattr(h, "model", None), "space", "") or "")
                                   if h is not None else ((_recalled(cap) or ("", False))[0]))(_peek(cap)),
        "peek_text": _can_text,
        "note_loaded": lambda cap, handle: _remember(cap, handle),
        "embed_audio": lambda abs_path: (lambda f: f(abs_path) if f else None)(_audio_embedder()),
        "embed_audio_text": lambda text: (lambda f: f(text) if f else None)(_audio_text_embedder()),
        "audio_handle": _audio_embedder,
    })