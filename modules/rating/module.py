import os
import re
import threading

from flask import request, jsonify

from modules import ui_kit as ui
from modules.model_broker import NoProviderError
from . import quality_heuristic, service
from . import stars as S

MANIFEST = {
    "id":          "rating",
    "name":        "Rating & quality",
    "version":     "1.4.0",
    "description": "Star ratings and image-quality scoring, per file, in bulk, or over the whole "
                   "library.",
    "core":        False,
    "requires":    ["metadata"],  # soft-needs an 'iqa' provider; degrades if none
    "after":       ["albums"],    # offers its sort as an album order while albums is on
    "pip":         [],
    "assets":      [],
}

## @property FEATURE
# The permission for user star ratings: read = see them, write = rate. Scoring with an
# IQA model is the separate ai.iqa.
FEATURE = "rating"
## @property _NUM_RE
# A rating: token's value: "<op>N" ("=" when no op).
_NUM_RE = re.compile(r"^(<=|>=|!=|<|>|=)?(-?\d+(?:\.\d+)?)$")


def _num_clause(expr, value):
    """! @brief `expr` against "<op>N" or "a..b"; ("", []) for a value it can't read."""
    value = str(value or "").strip().strip('"')
    try:
        if ".." in value:
            lo, hi = value.split("..", 1)
            return f"({expr} BETWEEN ? AND ?)", [float(lo), float(hi)]
        m = _NUM_RE.match(value)
        if not m:
            return "", []
        return f"({expr} {m.group(1) or '='} ?)", [float(m.group(2))]
    except ValueError:
        return "", []


def _migrate_legacy(db, log):
    """! @brief Fold the ratings the core files table held (rating / rating_user, the
    IQA columns, the older iqa_manual stars) into `ratings`, where a row lacks them, then
    blank those columns so a later clear is never undone. Idempotent; a no-op on a
    library that never had them."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(files)").fetchall()}
    blank = {"rating": "NULL", "rating_user": "0", "iqa_score": "NULL", "iqa_brisque": "NULL",
             "iqa_model": "NULL", "iqa_manual": "0"}
    blank = {c: v for c, v in blank.items() if c in cols}
    if not blank:
        return
    # rows still holding something; none once folded, so a later start reads one row at most
    held = " OR ".join(f"{c} IS NOT NULL" if v == "NULL" else f"COALESCE({c},0)<>0"
                       for c, v in blank.items())
    if not db.execute(f"SELECT 1 FROM files WHERE {held} LIMIT 1").fetchone():
        return
    n = 0
    if {"rating", "rating_user"} <= cols:
        n += db.execute(
            "INSERT INTO ratings(rel_path, user_stars) "
            "SELECT rel_path, rating FROM files WHERE COALESCE(rating_user,0)=1 AND rating > 0 "
            "ON CONFLICT(rel_path) DO UPDATE SET user_stars=excluded.user_stars "
            "WHERE ratings.user_stars IS NULL").rowcount
    if {"iqa_manual", "iqa_score"} <= cols:
        n += db.execute(
            "INSERT INTO ratings(rel_path, user_stars) "
            "SELECT rel_path, CAST(ROUND(iqa_score) AS INTEGER) FROM files "
            "WHERE COALESCE(iqa_manual,0)=1 AND ROUND(iqa_score) > 0 "
            "ON CONFLICT(rel_path) DO UPDATE SET user_stars=excluded.user_stars "
            "WHERE ratings.user_stars IS NULL").rowcount
    if "iqa_score" in cols:
        raw = "iqa_brisque" if "iqa_brisque" in cols else "NULL"
        model = "iqa_model" if "iqa_model" in cols else "NULL"
        manual = "AND COALESCE(iqa_manual,0)=0 " if "iqa_manual" in cols else ""
        n += db.execute(
            f"INSERT INTO ratings(rel_path, iqa_stars, iqa_raw, iqa_model) "
            f"SELECT rel_path, iqa_score, {raw}, {model} FROM files "
            f"WHERE iqa_score IS NOT NULL {manual}"
            f"ON CONFLICT(rel_path) DO UPDATE SET iqa_stars=excluded.iqa_stars, "
            f"iqa_raw=excluded.iqa_raw, iqa_model=excluded.iqa_model "
            f"WHERE ratings.iqa_stars IS NULL").rowcount
    db.execute(f"UPDATE files SET {', '.join(f'{c}={v}' for c, v in blank.items())} WHERE {held}")
    db.commit()
    if n:
        log.info(f"rating: folded {n} legacy rating(s) from the files table")



def star_text(score):
    """! @brief A rating's tile text: full stars, a half, "|" for an estimate under half a
    star; None when unrated."""
    if score is None:
        return None
    full = int(float(score))
    half = float(score) - full >= 0.5
    return ("\u2605" * full + ("\u00bd" if half else "")) or "|"

def register(host):
    """! @brief Wire the rating module into the app."""
    core = host.core
    svc = service.Rating(host)

    def tr(key, **params):
        """! @brief This module's text `key` ("rating.<key>" in locales/) in the request's
        language."""
        return core.t("rating." + key, None, **params)

    host.register_feature("ai.iqa", "Image quality (IQA)", section="ai_tooling",
                          section_label="AI Tooling", default="write")

    ## @brief The rating module OWNS the iqa_model setting now: declaring it here seeds
    # the default, persists it, and - via on_change - points the broker at the
    # chosen IQA provider. manager no longer has any iqa_model branch.
    def _on_iqa_model(new, old):
        ok, _ = host.broker.select("iqa", new)
        if ok:
            host.persist_model_selection(save=False)   # the settings save that fired this persists
    host.add_config_key("iqa_model", default="brisque",
                        on_change=_on_iqa_model)

    def _adopt_saved_pick():
        """! @brief A config from before the broker kept model picks has the IQA choice
        only in iqa_model: carry it over once every provider has registered."""
        pick = host.config.get("iqa_model")
        if pick and host.broker.selected_id("iqa") is None and host.broker.select("iqa", pick)[0]:
            host.persist_model_selection()
    host.on_startup(_adopt_saved_pick)

    def _to_stars(q, blank=False):
        """! @brief Normalized quality (0..1, higher=better) -> 0..5 half-stars.

        Blank/featureless images are capped at 1 star so undistorted junk can't score five."""
        if q is None:
            return None
        stars = round(5.0 * max(0.0, min(1.0, float(q))) * 2) / 2.0
        if blank:
            stars = min(stars, 1.0)
        return stars

    def _selected_iqa_id():
        return host.broker.selected_id("iqa")

    # -- table + consistency check ----------------------------------------
    def _consistency_check(db):
        """! @brief Startup: fold the legacy core columns in once, then drop rows of files
        that no longer exist (a scan or a re-index re-populates)."""
        try:
            _migrate_legacy(db, host.logger)
        except Exception as e:
            host.logger.error(f"rating migration: {e}")
        try:
            rows = db.execute("SELECT rel_path FROM ratings").fetchall()
            gone = [r["rel_path"] for r in rows
                    if not host.safe_path(host.media_dir, r["rel_path"])
                    or not os.path.exists(host.safe_path(host.media_dir, r["rel_path"]))]
            for i in range(0, len(gone), 400):
                chunk = gone[i:i+400]
                host.update_file(table="ratings", where=("rel_path IN (%s)" % ",".join("?" * len(chunk)), chunk),
                                 remove=True, dont_write=True, commit=False)
            db.commit()
            if gone:
                host.logger.info(f"rating: pruned {len(gone)} stale cache rows")
        except Exception as e:
            host.logger.error(f"rating consistency check: {e}")

    host.add_table(service.DDL, kind="mirrored", check=_consistency_check)  # user_stars mirror the file; iqa_* recompute

    # -- the feature and the service --------------------------------------
    def _set_action(rel, stars):
        """! @brief The feature's set: only files the requester may write."""
        if not host.check_path(rel, write=True):
            raise PermissionError(f"no write access to {rel}")
        return svc.set(rel, stars)

    file_param = {"type": "string", "description": "the file's rel path"}
    host.register_feature(FEATURE, "Star ratings (write=rate)", section="annotations",
                          section_label="Image annotations", default="write",
                          role_defaults={"viewer": "read", "uploader": "block"}, actions={
        "get": {"fn": svc.get, "level": "read",
                "description": "A file's rating: {stars, iqa, user, effective}.",
                "params": {"type": "object", "properties": {"rel": file_param}, "required": ["rel"]}},
        "set": {"fn": _set_action, "description": "Set a file's user rating (1..5; null or 0 clears).",
                "params": {"type": "object", "properties": {
                    "rel": file_param, "stars": {"type": ["integer", "null"]}}, "required": ["rel", "stars"]}},
    })
    host.provide_service("rating", svc)

    # -- the mirror follows the files -------------------------------------
    host.on("file.indexed", lambda rel_path, abs_path=None: svc.refresh(rel_path, abs_path))

    def _metadata_changed(rel_path, abs_path=None, fields=()):
        """! @brief A metadata write that may have touched the rating: re-read it."""
        if S.touches(fields):
            svc.refresh(rel_path, abs_path)
    host.on("file.metadata_changed", _metadata_changed)
    host.on("file.deleted", lambda rel_path: svc.drop(rel_path))
    host.on("file.renamed", lambda old_rel, new_rel: svc.repoint(old_rel, new_rel))

    def _on_sidecar_rebuild(rel_path):
        held = svc.get(rel_path)["stars"]
        return (lambda: svc.set(rel_path, held)) if held else None
    host.on("sidecar.rebuild", _on_sidecar_rebuild)
    host.on("library.sync", lambda direction, rel_paths=None:
            svc.rebuild(rel_paths) if direction == "pull" else None)

    # once per install: a library indexed while this module was off (or before it read
    # ratings from the files) is read in the background; later files come by file.indexed
    host.add_config_key("rating_backfilled", default=False)

    def _backfill():
        """! @brief Read every file's rating into the mirror once, in the background."""
        if host.config.get("rating_backfilled"):
            return
        if not host.db().execute("SELECT 1 FROM files LIMIT 1").fetchone():
            host.set_config("rating_backfilled", True)       # empty library: index does it
            return

        def run():
            svc.rebuild()
            host.set_config("rating_backfilled", True)
        threading.Thread(target=run, daemon=True, name="rating_backfill").start()
    host.on_startup(_backfill)

    # -- storage tiers: rated 3+ go ahead of unrated files, 2- behind them ---
    _NEUTRAL = 2.5

    def _tier_priority(rels):
        """! @brief {rel: stars - 2.5} of the files you rated (an IQA estimate never counts)."""
        return {rel: stars - _NEUTRAL for rel, stars in svc.user_stars(rels).items()}
    tiering = getattr(core, "tiering", None)
    if tiering is not None and hasattr(tiering, "register_priority"):
        tiering.register_priority(_tier_priority)

    # -- search, sort, listing rows ---------------------------------------
    def _rating_token(negate):
        """! @brief rating:>=4 / rating:3..5 over the effective rating (unrated files never match)."""
        def handler(tok, value):
            sql, params = _num_clause(service.EFFECTIVE_SQL, value)
            if not sql:
                return "", []
            return (f"NOT {sql}" if negate else sql), params
        return handler
    host.register_search_type("rating:", _rating_token(False), feature=FEATURE,
                              help="rating:>=4 | rating:3..5 - stars (yours, else the IQA estimate) "
                                   "(-rating: negates)")
    host.register_search_type("-rating:", _rating_token(True), feature=FEATURE)
    host.search_help.pop("-rating:", None)

    prev_is = host.search_types.get("is:")
    is_values = {"rated": f"{service.USER_SQL} IS NOT NULL",
                 "unrated": f"{service.USER_SQL} IS NULL"}

    def _is_token(tok, value):
        """! @brief is:rated / is:unrated (a user rating or not); other values go to
        whoever handled is: before."""
        sql = is_values.get(str(value or "").strip().strip('"').lower())
        if sql:
            return sql, []
        return prev_is(tok, value) if prev_is else ("", [])
    host.register_search_type("is:", _is_token, feature=FEATURE,
                              help="is:rated / is:unrated - has a star rating you set / has none")
    host.register_sort_key("rating", f"({service.EFFECTIVE_SQL} IS NULL), {service.EFFECTIVE_SQL}",
                           help="rating: stars (yours, else the IQA estimate); unrated last")
    als = host.get_service("albums")
    if als is not None:
        als.register_sort("-rating", "rating.ui.sort_desc")
        als.register_sort("rating", "rating.ui.sort_asc")

    def _row(rec):
        """! @brief A rating record as row fields: rating (your stars), rating_user, rating_iqa
        (the estimate), effective_rating (yours, else the estimate), and the tile badge's
        stars in rating_stars_user (yours: amber) or rating_stars_est (the estimate: muted)."""
        eff, mine = rec["effective"], bool(rec["user"])
        text = star_text(eff)
        return {"rating": rec["stars"], "rating_user": rec["user"], "rating_iqa": rec["iqa"],
                "effective_rating": eff,
                "rating_stars_user": text if mine else None, "rating_stars_est": None if mine else text}

    def _enricher(db, rel_paths):
        """! @brief The rating row fields (_row) on listing and metadata rows."""
        out = {}
        try:
            for rel, rec in svc.get_many(rel_paths).items():
                out[rel] = _row(rec)
        except Exception as e:
            host.logger.error(f"rating enricher: {e}")
        return out
    host.register_file_enricher(_enricher)

    # -- pipeline 'rate' stage --------------------------------------------
    ## @brief Scores the image with the selected IQA provider, WRITES the star to the
    # ratings table (so it shows up everywhere ratings do), AND returns the
    # result downstream so later pipeline nodes can branch on quality. When the
    # module is disabled the stage isn't registered and the pipeline no-ops it.
    def _pipeline_rate(img_bgr, rel_path=None, **_):
        try:
            detect = host.request_model("iqa")
        except NoProviderError as e:
            return {"quality": None, "stars": None,
                    "note": tr("msg.no_model", reason=e.reason)}
        res = detect(img_bgr, rel_path=rel_path) or {}
        q = res.get("quality")
        stars = _to_stars(q)
        if rel_path and stars is not None:
            try:
                _write_iqa(host.db(), rel_path, stars, res.get("raw"),
                           _selected_iqa_id())
                host.db().commit()
            except Exception as e:
                host.logger.error(f"pipeline rate write {rel_path}: {e}")
        return {"quality": q, "stars": stars, "raw": res.get("raw")}
    host.register_pipeline_stage("rate", _pipeline_rate,
                                 label="Rate (image quality)")

    def _write_iqa(db, rel_path, stars, raw, model):
        """! @brief IQA estimate: a DB cache only (recomputable), never written to the file."""
        svc.set_iqa(rel_path, stars, raw, model)

    ## @brief Background sweep (Models -> Image quality -> "Run in background"): images
    # with no user rating that the background IQA model hasn't scored yet.
    def _bg_pending(db, n, after=""):
        model = host.broker.selected_id("iqa", "bg") or ""
        return [r["rel_path"] for r in db.execute(
            "SELECT f.rel_path FROM files f LEFT JOIN ratings r ON r.rel_path=f.rel_path "
            "WHERE f.media_kind='image' AND (f.comic_folder IS NULL OR f.comic_folder='') "
            "AND (r.rel_path IS NULL OR (r.user_stars IS NULL AND "
            "(r.iqa_stars IS NULL OR COALESCE(r.iqa_model,'')<>?))) "
            "AND f.rel_path > ? ORDER BY f.rel_path LIMIT ?", (model, after, n)).fetchall()]

    def _bg_run(rel, fp, detect):
        img = core.read_image(fp)
        img = core.to_bgr(img) if img is not None else None
        if img is None:
            raise RuntimeError("decode failed")
        res = detect(core.object_grouping.downscale_to_cap(img), rel_path=rel)
        stars = _to_stars(res.get("quality"))
        if stars is None:
            raise RuntimeError("no score")
        db = host.db()
        _write_iqa(db, rel, stars, res.get("raw"), host.broker.selected_id("iqa", "bg") or "")
        db.commit()
    def _bg_progress(db):
        """! @brief Images rated by hand or scored by the background model, of all."""
        model = host.broker.selected_id("iqa", "bg") or ""
        total = db.execute("SELECT COUNT(*) FROM files WHERE media_kind='image' "
                           "AND (comic_folder IS NULL OR comic_folder='')").fetchone()[0]
        done = db.execute(
            "SELECT COUNT(*) FROM files f JOIN ratings r ON r.rel_path=f.rel_path "
            "WHERE f.media_kind='image' AND (f.comic_folder IS NULL OR f.comic_folder='') "
            "AND (r.user_stars IS NOT NULL OR (r.iqa_stars IS NOT NULL AND COALESCE(r.iqa_model,'')=?))",
            (model,)).fetchone()[0]
        return {"done": done, "total": total}
    host.add_background_sweep("iqa", _bg_pending, _bg_run, progress=_bg_progress)

    # -- endpoints --------------------------------------------------------
    def api_iqa_models():
        # Model list now comes from the broker's iqa providers, not iqa.py.
        provs = host.broker.providers_for("iqa")
        models = [{"id": p["id"], "label": p["label"],
                   "available": p["available"]} for p in provs]
        return jsonify({"success": True, "models": models,
                        "active": _selected_iqa_id()})

    def iqa_set():
        """! @brief POST {filename, stars}: set (1..5) or clear (null / 0) your rating."""
        body = request.json or {}
        fn = body.get("filename", "")
        fp = host.safe_path(host.media_dir, fn)
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": core.t("errors.file_not_found", None)})
        if not host.check_path(core.rel(fp), write=True):
            return jsonify({"success": False, "error": core.t("errors.feature_not_permitted", None)}), 403
        try:
            S.clamp(body.get("stars"))
        except (TypeError, ValueError):
            return jsonify({"success": False, "error": tr("msg.bad_stars")})
        rel = core.rel(fp)
        res = svc.set(rel, body.get("stars"))
        if not res.get("success"):
            return jsonify({"success": False, "error": res.get("error")})
        rec = svc.get_many([rel]).get(rel)
        # tiles: the file's tile shows the new stars at once (ui_kit reply)
        return jsonify({"success": True, "stars": res["stars"], "tiles": {rel: _row(rec)} if rec else {}})

    def iqa_scan():
        body = request.json or {}
        folder = (body.get("folder") or "").strip()
        force = bool(body.get("force"))
        filenames = body.get("filenames") or ([body["filename"]] if body.get("filename") else [])
        db = host.db()
        try:
            detect = host.request_model("iqa")
        except NoProviderError as e:
            return jsonify({"success": False,
                            "error": tr("msg.no_model", reason=e.reason)})
        if not filenames:
            clauses = ["(comic_folder IS NULL OR comic_folder='')"]
            params = []
            if folder == '/':
                clauses.append("rel_path NOT LIKE '%/%'")
            elif folder:
                f = folder.strip('/').replace('\\', '/')
                clauses.append("rel_path LIKE ? AND rel_path NOT LIKE ?")
                params += [f + '/%', f + '/%/%']
            where = " WHERE " + " AND ".join(clauses)
            rows = db.execute(
                f"SELECT rel_path FROM files{where}", params).fetchall()
            have = {r["rel_path"]: r for r in db.execute(
                "SELECT rel_path, user_stars, iqa_stars, iqa_model FROM ratings").fetchall()}
            active = _selected_iqa_id()
            filenames = []
            for r in rows:
                rp = r["rel_path"]; cur = have.get(rp)
                if cur and cur["user_stars"] is not None:
                    continue                      # user rating wins; skip
                if not force and cur and cur["iqa_stars"] is not None \
                   and (cur["iqa_model"] or "") == active:
                    continue                      # already scored by this model
                filenames.append(rp)
        if not filenames:
            return jsonify({"success": True, "scored": 0, "total": 0,
                            "note": tr("msg.nothing")})
        total = len(filenames); scored = 0
        for i, fn in enumerate(filenames):
            fp = host.safe_path(host.media_dir, fn)
            if not fp or not os.path.exists(fp):
                continue
            try:
                img = core.read_image(fp)
                img = core.to_bgr(img) if img is not None else None
                if img is not None:
                    img = core.object_grouping.downscale_to_cap(img)
            except Exception:
                img = None
            if img is None:
                continue
            res = detect(img, rel_path=fn)        # {raw, quality}
            stars = _to_stars(res.get("quality"))
            if stars is None:
                continue
            _write_iqa(db, fn, stars, res.get("raw"), _selected_iqa_id())
            scored += 1
            if scored % 25 == 0:
                db.commit()
            host.set_status(f"[IQA] {i+1}/{total} scored...")
        db.commit()
        host.set_status(f"IQA scan complete - scored {scored} image(s).")
        # a few files (Rate on the open one): their tiles show the new stars (ui_kit reply)
        tiles = {rel: _row(rec) for rel, rec in svc.get_many(filenames).items()} if total <= 50 else {}
        return jsonify({"success": True, "scored": scored, "total": total, "tiles": tiles,
                        "message": core.t("rating.ui.scored", None, scored=scored, total=total)})

    def quality_sweep():
        """! @brief Score image quality with the picked IQA model and flag junk for
        review (files.flagged_delete / flag_reason), so it shows in the review
        queue. Was a core route; lives here with the rest of IQA.

        Body:
          filenames     optional list; default = whole library
          brisque_bad   optional threshold (higher = stricter; legacy 0..100 scale)
          quality_bad   optional normalised threshold 0..1 (preferred)
          flag_junk     write flags to files table (default True)
          dry_run       if True, score but don't write flags (default False)
        """
        try:
            detect = host.request_model("iqa")
        except NoProviderError as e:
            return jsonify({"success": False, "error": tr("msg.no_model", reason=e.reason)})
        body = request.json or {}
        db = host.db()
        filenames = body.get("filenames") or []
        if not filenames:
            rows = db.execute("SELECT rel_path, width, height FROM files "
                              "WHERE (comic_folder IS NULL OR comic_folder='')").fetchall()
            filenames = sorted(r["rel_path"] for r in rows
                               if not (r["width"] and r["height"])
                               or min(r["width"], r["height"]) >= core.object_grouping.MIN_IMAGE_PX)
        if not filenames:
            return jsonify({"success": False, "error": tr("msg.none_eligible")})
        bb = body.get("brisque_bad"); qb = body.get("quality_bad")
        write_flags = bool(body.get("flag_junk", True)) and not body.get("dry_run")
        total = len(filenames)
        bad, scored = [], 0
        for i, fn in enumerate(filenames):
            fp = host.safe_path(host.media_dir, fn)
            if not fp or not os.path.exists(fp):
                continue
            try:
                img = core.read_image(fp)
                img = core.object_grouping.downscale_to_cap(core.to_bgr(img)) if img is not None else None
            except Exception:
                img = None
            if img is None:
                continue
            try:
                sc = detect(img)
                r = quality_heuristic.assess(img, sc.get("quality"), raw=sc.get("raw"),
                                             model=_selected_iqa_id(),
                                             quality_bad=float(qb) if qb is not None else None,
                                             brisque_bad=float(bb) if bb is not None else None)
            except Exception as e:
                host.logger.error(f"quality sweep {fn}: {e}")
                continue
            scored += 1
            if r.get("bad"):
                bad.append(fn)
                if write_flags:
                    # The flag lives in the sidecar like every other flag.
                    host.update_file(fn, set={"flag": {"delete": True,
                                                       "reason": r.get("reason") or "low quality"}})
            if scored % 25 == 0:
                db.commit()
            host.set_status(f"[quality] {i+1}/{total}")
        db.commit()
        host.set_status("Quality sweep complete.")
        return jsonify({"success": True, "scored": scored, "total": total,
                        "flagged": sorted(bad)[:500], "wrote_flags": write_flags})

    host.add_route("/api/iqa_models", api_iqa_models, feature="ai.iqa")
    host.add_route("/api/quality_sweep", quality_sweep, methods=["POST"], feature="ai.iqa", level="write")
    host.add_route("/api/rating/set", iqa_set, methods=["POST"], feature=FEATURE, level="write")
    host.add_route("/api/iqa_set", iqa_set, methods=["POST"], feature=FEATURE, level="write",
                   endpoint="rating_iqa_set")   # the old name, kept for scripts
    host.add_route("/api/iqa_scan", iqa_scan, methods=["POST"], feature="ai.iqa", level="write")

    # -- Rate selected / Rate library, the stars of the open file and of every tile: declared,
    #    so the page and the desktop app draw the same (no script of the module's own) -------
    T = lambda k, **p: core.t("rating.ui." + k, None, **p)

    def stars_strip():
        """! @brief QUALITY: the open file's stars (yours, else the estimate) as a star rating
        (ui_kit.stars: a click or keys 1-5 set it), Clear, and Rate (score it now)."""
        fn = request.args.get("filename") or ""
        fp = host.safe_path(host.media_dir, fn)
        if not fp or not os.path.exists(fp):
            return {"view": {"hidden": True}}
        rec = svc.get_many([core.rel(fp)]).get(core.rel(fp)) or {}
        score, mine = rec.get("effective"), bool(rec.get("user"))
        may = host.can(FEATURE, "write")
        label = "{}/5".format(score) if score is not None else T("unscored")
        if mine:
            label += " \u00b7 " + T("manual")
        acts = []
        if may and score is not None:
            acts.append(ui.row_action(T("clear"), url="/api/rating/set", body={"stars": None},
                                      variant="neutral", title=T("clear_tip")))
        if host.can("ai.iqa", "write"):
            acts.append(ui.row_action("\u2605 " + T("rate"), url="/api/iqa_scan", body={"force": True},
                                      variant="ok", title=T("rate_tip")))
        return {"view": {
            "lines": [T("quality").upper()],
            "stars": ui.stars(score, url="/api/rating/set" if may else None, label=label,
                              estimate=score is not None and not mine,
                              titles=[T("stars" if i > 1 else "star", n=i) for i in range(1, 6)]),
            "actions": acts}}
    host.add_panel("rating_stars", T("quality"), place="area:editor_fields", feature=FEATURE,
                   blocks=[ui.status(stars_strip)])
    # the tile badge: your stars amber, the estimate muted ("|" an estimate below half a star)
    host.add_tile_badge("rating_stars_user", "{value}", title=T("yours_badge"), tone="warn", feature=FEATURE)
    host.add_tile_badge("rating_stars_est", "{value}", title=T("estimated_badge"), tone="muted", feature=FEATURE)
    # an action (the actions module's picker and favorites): the picked IQA model on the
    # open file or the selection (iqa_scan reads the request's filename / filenames)
    host.register_action("rate", T("rate_quality"), group="quality", run=lambda body: iqa_scan(),
                         bulk=lambda body: iqa_scan(), feature="ai.iqa", busy=T("rating"),
                         title=T("rate_selected_tip"), on_done="refile", bulk_on_done="reload")
    host.add_button("review_actions", "rate_library", T("rate_library"), url="/api/iqa_scan", needs=None,
                    feature="ai.iqa", variant="ok", busy=T("rating"), title=T("rate_library_tip"),
                    on_done="reload")
    host.logger.info("rating module: service, feature, ratings table, search and iqa endpoints registered")
