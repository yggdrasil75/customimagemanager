"""! @file
@brief Personal IQA - learns the user's own taste from their star ratings.
======================================================================
Tokens per image (see net.py):
  embed     whole image through the encoder            (encoder picked below)
  tile      3x3 full-resolution tiles through the same encoder (detail survives)
  face      aligned 106-pt facial geometry + head pose, one token per face,
            read from face_regions.shape (written by the face scan)
  face_raw  that face's box in the frame (cx, cy, w, h), un-normalised
  pose17 / pose133 / *_raw / bones   per person, produced by the pose side
            ("pose.tokens" service: routes to the provider's own conversion
            for non-COCO skeletons, else the COCO default in pose/skeleton.py:
            normalised, raw-in-frame, and segment lengths / torso).
No hand-made judgements: every token is data the models produced, in a
normalised and an un-normalised form, and the scorer learns what rates.
An image is trained on when the required models RAN on it (face/pose
"done"), whether or not they found anything, so non-human photos count.
  iqa       base no-reference IQA score (a different provider) on the full-res image
  tags      the file's tags, hashed
  tag_text  one token per tag / object class / camera / caption through the
            embed.text provider, so unseen tags land near related ones
  box_tag   one token per stored region (sidecar mwg-rs) that carries tags or a
            description: embed.text of "class: tags; description" concatenated
            with [cx, cy, w, h, confirmed], so "black hair" stays attached to
            the box it was written on. Stored regions also replace the live
            detector pass as the object boxes when the sidecar has them.
  object / object_raw   one per background-detector box: crop embedding +
            [cx, cy, w, h, conf, log_area, aspect, sharpness]
  region / region_raw   one per segment mask and per depth band (near/mid/far):
            masked-crop embedding + geometry, mean/std depth, sharpness, kind
  tile_raw  tile position + sharpness;  style  hue histogram + tone stats;
  depth     depth histogram, foreground fraction, DoF proxy, subject/background gap;
  comp      thirds offset, subject size, box count, horizon angle;
  exif      focal / aperture / ISO / exposure / megapixels / aspect / bits-per-pixel.
  mode      [detail level 0..1, vigorous flag]. Mode decides how much is extracted
            (vigorous: 5x5 tiles, 16 objects, 10 regions; simple: 2x2, 3, 3) and
            gates every token type inside the scorer, so a simple image is scored
            on its foreground and a detailed one on the small stuff too.
            personal_iqa_mode = auto (by detail level) | simple | vigorous.
All of these are derived from passes that already ran (detector, segmenter,
depth, the encoder) or from file metadata - see extra.py.

Source of truth stays where the app keeps it: tags in files/XMP, pose in the
sidecar, faces in face_regions - all read live at train and score time. The
only thing cached here is the encoder + base-IQA output, keyed on file mtime
and the encoder/base ids, because those are the expensive, image-only parts.

Training: fixed hash-based 15% validation split; retrain = new ratings + 4x
random replay of already-seen ones; val MSE + Spearman reported; the provider
is only 'available' once it beats the base IQA's Spearman on the val set.
Capacity tier follows the rating count; growing vs rebuilding is a setting.
"""
import json, os, random, threading, time, zlib

from flask import jsonify

from modules.model_broker import NoProviderError
from optional_deps import optional_import

torch, _HAVE_TORCH = optional_import("torch")
AVAILABLE = _HAVE_TORCH
UNAVAILABLE_REASON = "torch not installed"
if _HAVE_TORCH:
    from . import net
from . import extra as ex
import functools
import numpy as np
import model_registry

MANIFEST = {
    "id":          "personal_iqa",
    "name":        "Personal IQA (learned taste)",
    "version":     "1.0.1",
    "description": "Quality scorer trained on your star ratings. Needs torch.",
    "core":        False,
    "requires":    ["rating"],
    "after":       ["people", "pose", "tagging"],
    "pip":         ["torch"],
}

_DDL = """
CREATE TABLE IF NOT EXISTS personal_iqa_cache (
    rel_path TEXT PRIMARY KEY,
    mtime    REAL,
    key      TEXT,      -- encoder id + base iqa id + grid; mismatch = recompute
    embed    TEXT,      -- json [floats]
    tiles    TEXT,      -- json [[floats], ...]
    base_iqa REAL,
    trained  INTEGER DEFAULT 0   -- 1 once used in a training pass (replay pool)
);
"""
_KEY = "iqa:personal"
VAL_PCT, MIN_RATINGS = 15, 50
MODE_AUG_P = 0.3            # share of vigorous training samples also shown in simple mode
TAG_CAP = 2048              # safety only: every tag becomes a token (one cached text embed each, order irrelevant)
# Token types a sample MUST have to be trained on. The point of the personal
# scorer is "idealised proportions + expression + a clear view", so an image
# with no pose or no face teaches nothing about that and is skipped rather
# than turning this into yet another blur detector. personal_iqa_required
# (comma list of embed, iqa, face, pose, tags) overrides.
REQUIRED_DEFAULT = "embed,iqa,face,pose"


TOKEN_DIMS = {"face": 215, "face_raw": 4, "pose17": 34, "pose17_raw": 51, "pose133": 266,
              "pose133_raw": 399, "bones": 18, "iqa": 1,   # pose dims mirror pose/skeleton.TOKEN_DIMS
              "tile_raw": ex.TILE_RAW_DIM, "object_raw": ex.OBJ_RAW_DIM, "region_raw": ex.REGION_RAW_DIM,
              "style": ex.STYLE_DIM, "depth": ex.DEPTH_DIM, "comp": ex.COMP_DIM, "exif": ex.EXIF_DIM,
              "mode": 2}
MODES = {"simple": {"grid": 2, "objects": 3, "regions": 3}, "vigorous": {"grid": 5, "objects": 16, "regions": 10}}
DETAIL_SPLIT = 0.5          # auto mode: detail level at or above this = vigorous
# encoder-sized token types (dims read from the data): embed, tile, object, region, tag_text


def missing_parts(feats, required):
    """! @brief Which required parts were NOT produced. For face/pose this means the model
    did not run on the image (a landscape with zero faces still counts as done),
    so non-human photos train too; embed/iqa/tags must simply be present."""
    proc = feats.get("_processed") or {}
    have = {"embed": bool(feats.get("embed")), "iqa": bool(feats.get("iqa")),
            "face": bool(proc.get("face")), "pose": bool(proc.get("pose")),
            "tags": bool(proc.get("tags")) or any(feats.get("tags") or []),
            "detect": bool(proc.get("detect")), "segment": bool(proc.get("segment")),
            "depth": bool(proc.get("depth"))}
    return [r for r in required if not have.get(r, True)]
REPLAY_RATIO, EPOCHS, BATCH, LR = 4, 5, 64, 1e-3


def _is_val(rel_path):
    return zlib.crc32(rel_path.encode()) % 100 < VAL_PCT


def register(host):
    core = host.core

    def tr(key, **params):
        """! @brief This module's text `key` ("personal_iqa.<key>" in locales/) in the request's language."""
        return core.t("personal_iqa." + key, None, **params)

    host.add_settings_tab("personal_iqa", "Personal IQA")
    host.add_table(_DDL, kind="cache")
    host.add_config_key("personal_iqa_base", default="nima")
    host.add_config_key("personal_iqa_encoder", default="")       # "" = the selected embed provider
    host.add_config_key("personal_iqa_grow", default=False)       # tier change: grow (Net2Net) vs rebuild
    host.add_config_key("personal_iqa_mode", default="auto", validate=lambda v: v if v in ("auto", "simple", "vigorous") else "auto")
    host.add_config_key("personal_iqa_required", default=REQUIRED_DEFAULT, validate=lambda v: str(v or ""))
    host.add_settings_field(key="personal_iqa_required", label="Required data per training image",
                            kind="text", pane="module",
                            help="Comma list: embed, iqa, face, pose, tags, detect, segment, depth.")
    # personal_iqa_cache.extra: faces + pose for images OUTSIDE the library
    # (iqa_train datasets), which have no face_regions rows or sidecar.
    host.on_startup(lambda: _migrate())

    def _migrate():
        for col in ("extra", "more"):      # more: objects/regions/depth/style/comp/exif/tile_raw json
            try:
                host.db().execute(f"ALTER TABLE personal_iqa_cache ADD COLUMN {col} TEXT")
                host.db().commit()
            except Exception:
                pass

    def required():
        return [r.strip() for r in str(host.config.get("personal_iqa_required") or "").split(",") if r.strip()]
    host.add_config_key("personal_iqa_sizes", default=net.sizes_text() if _HAVE_TORCH else "",
                        validate=lambda v: str(v or ""))
    host.add_settings_field(key="personal_iqa_sizes", label="Personal IQA size table", kind="textarea",
                            pane="module", help="One per line: name width depth (width a multiple of 8).")

    ckpt_path = os.path.join(model_registry.model_dir("personal_iqa", "iqa"), "scorer.pt")
    state = {"busy": False, "text": "", "last": None, "metrics": None}

    def _cap(cap, provider=None):
        try:
            return host.request_model(cap, provider=provider or None)
        except NoProviderError:
            return None

    def _cache_key():
        return f"{host.config.get('personal_iqa_encoder') or host.broker.selected_id('embed')}|" \
               f"{host.config.get('personal_iqa_base')}|{host.config.get('personal_iqa_mode') or 'auto'}|" \
               + "|".join(str(host.broker.selected_id(c) or "") for c in ("detect", "segment", "depth"))

    @functools.lru_cache(maxsize=20000)
    def _text_vec(text, _provider):
        """! @brief embed.text of one tag, memoised per provider (tags repeat across the library)."""
        fn = _cap("embed.text")
        try:
            v = fn(text) if fn else None
            return tuple(float(x) for x in v) if v is not None else None
        except Exception:
            return None

    def _tag_text(names):
        pid = host.broker.selected_id("embed.text") or ""
        if not pid:
            return []
        vs = [_text_vec(n, pid) for n in names[:TAG_CAP]]
        return [list(v) for v in vs if v]

    def _box_tags(box_texts):
        """! @brief [(text, cx, cy, w, h, confirmed)] -> box_tag rows: text embed ++ geometry."""
        pid = host.broker.selected_id("embed.text") or ""
        out = []
        for text, *geo in (box_texts or [])[:TAG_CAP]:
            v = _text_vec(text, pid) if pid else None
            if v:
                out.append(list(v) + [float(x) for x in geo])
        return out

    # -- expensive, image-only parts (cached on mtime+key) ----------------
    def _encode(img, fp=None):
        """! @brief Every image-only part: whole/tile/object/region embeddings, base IQA,
        depth/style/comp/exif vectors. Returns a dict; all lists are token rows."""
        enc = _cap("embed", host.config.get("personal_iqa_encoder"))
        cap = core.object_grouping.downscale_to_cap
        small = cap(img)
        H, W = img.shape[:2]
        o = {"embed": [], "tile": [], "tile_raw": [], "object": [], "object_raw": [], "region": [],
             "region_raw": [], "depth": [], "style": [], "comp": [], "exif": [], "mode": [], "names": [], "proc": {},
             "_ms": {}}                     # per-stage wall ms, for the efficiency profile (not cached)
        _t = [time.perf_counter()]
        def lap(stage):
            now = time.perf_counter(); o["_ms"][stage] = round((now - _t[0]) * 1000, 2); _t[0] = now
        detail = ex.detail_level(small, W, H)
        want = host.config.get("personal_iqa_mode") or "auto"
        vig = detail >= DETAIL_SPLIT if want == "auto" else want == "vigorous"
        o["mode"] = [[detail, 1.0 if vig else 0.0]]
        M = MODES["vigorous" if vig else "simple"]
        GRID = M["grid"]
        lap("detail")
        def emb(x):
            try:
                v = enc(cap(x)) if enc is not None and x is not None and x.size else None
                return [float(a) for a in v] if v is not None else None
            except Exception as e:
                host.logger.error(f"personal_iqa encode: {e}"); return None
        if v := emb(img):
            o["embed"] = [v]
        lap("embed")
        for gy in range(GRID):
            for gx in range(GRID):
                t = img[gy * H // GRID:(gy + 1) * H // GRID, gx * W // GRID:(gx + 1) * W // GRID]
                if v := emb(t):
                    o["tile"].append(v); o["tile_raw"].append(ex.tile_raw(gx, gy, GRID, t))
        lap("tiles")
        # boxes from the background detector; top MAX_OBJECTS by area, crops at native res
        boxes, o["box_texts"] = [], []
        if fp:                       # sidecar regions first: boxes already found, with their own tags
            try:
                for r in core.read_metadata(fp).get("regions") or []:
                    if not all(k in r for k in ("cx", "cy", "w", "h")):
                        continue
                    conf = 1.0 if r.get("confirmed") else 0.7
                    boxes.append({"class_name": r.get("class_name"), "cx": r["cx"], "cy": r["cy"], "w": r["w"],
                                  "h": r["h"], "conf": conf})
                    tags = [t["tag"] if isinstance(t, dict) else str(t) for t in r.get("region_tags") or []]
                    tags = [t for t in tags if t]
                    desc = str(r.get("region_description") or "").strip()
                    if tags or desc:
                        text = f"{r.get('class_name') or 'object'}: {', '.join(tags)}" + (f"; {desc}" if desc else "")
                        o["box_texts"].append((text[:500], r["cx"], r["cy"], r["w"], r["h"], conf))
                if boxes:
                    o["proc"]["detect"] = True
            except Exception as e:
                host.logger.warning(f"personal_iqa regions {fp}: {e}")
        if not boxes and (fn := _cap("detect")):
            try:
                boxes = [b for b in (fn(small) or []) if isinstance(b, dict)]
                o["proc"]["detect"] = True
            except Exception as e:
                host.logger.warning(f"personal_iqa detect: {e}")
        boxes.sort(key=lambda b: -float(b.get("w", 0)) * float(b.get("h", 0)))
        for b in boxes[:M["objects"]]:
            c = ex.crop(img, b)
            if v := emb(c):
                o["object"].append(v); o["object_raw"].append(ex.object_raw(b, c))
                if b.get("class_name"):
                    o["names"].append(str(b["class_name"]))
        lap("objects")
        # depth on the downscaled frame, bands + scalars
        d01 = None
        if fn := _cap("depth"):
            try:
                dm = fn(small)
                if dm is not None:
                    d01 = ex.norm_depth(dm, small.shape); o["proc"]["depth"] = True
                    o["depth"] = [ex.depth_vec(d01, small, boxes)]
            except Exception as e:
                host.logger.warning(f"personal_iqa depth: {e}")
        lap("depth")
        masks = [(m, 0) for m in ex.band_masks(d01)] if d01 is not None else []
        if fn := _cap("segment"):
            try:
                segs = [m for m in (fn(small) or []) if isinstance(m, dict) and m.get("mask")]
                o["proc"]["segment"] = True
                pm = [(ex.polygon_mask(m["mask"], small.shape), 1, m.get("class_name")) for m in segs]
                pm.sort(key=lambda x: -x[0].sum())
                for m, k, name in pm[:M["regions"]]:
                    masks.append((m, k))
                    if name:
                        o["names"].append(str(name))
            except Exception as e:
                host.logger.warning(f"personal_iqa segment: {e}")
        for m, kind in masks:
            c, bb = ex.masked_crop(small, m)
            if c is not None and (v := emb(c)):
                o["region"].append(v); o["region_raw"].append(ex.region_raw(m, bb, d01, c, kind))
        lap("regions")
        if fn := _cap("classify"):
            try:
                cl = fn(small) or []
                if cl and cl[0].get("class_name"):
                    o["names"].append("type:" + str(cl[0]["class_name"]))
            except Exception:
                pass
        try:
            o["style"] = [ex.style(small)]
            o["comp"] = [ex.composition(boxes, small)]
        except Exception as e:
            host.logger.warning(f"personal_iqa style/comp: {e}")
        raw = {}
        if fp:
            exif_svc = host.get_service("exif") or {}
            try:
                raw = (exif_svc["read_raw"](fp)[0] or {}) if "read_raw" in exif_svc else {}
            except Exception:
                pass
            try:
                o["exif"] = [ex.exif_vec(raw, W, H, os.path.getsize(fp))]
            except Exception:
                pass
            o["names"] += ex.exif_tags(raw)
        lap("style_comp_exif")
        base_q = None
        base = host.config.get("personal_iqa_base") or ""
        if base and base != "personal" and (fn := _cap("iqa", base)):
            try:
                base_q = (fn(img) or {}).get("quality")
            except Exception:
                pass
        o["base_iqa"] = base_q
        lap("base_iqa")
        return o

    def _path(rel_path):
        # "ext:<abs path>" = an image outside the library (iqa_train datasets);
        # it shares the feature cache (keyed on that string) but never joins ratings.
        return rel_path[4:] if rel_path.startswith("ext:") else host.safe_path(host.media_dir, rel_path)

    def _decode(rel_path):
        return core.to_bgr(core.read_image(_path(rel_path)))

    _MORE = ("tile_raw", "object", "object_raw", "region", "region_raw", "depth", "style", "comp", "exif",
             "mode", "names", "proc", "box_texts")

    def _cached(db, rel_path, mtime):
        """! @brief Encoder/detector/depth/base outputs for one file; on miss decodes at FULL
        resolution, computes and stores. Returns the _encode dict."""
        key = _cache_key()
        row = db.execute("SELECT * FROM personal_iqa_cache WHERE rel_path=?", (rel_path,)).fetchone()
        if row and row["mtime"] == mtime and row["key"] == key and row["more"]:
            o = json.loads(row["more"])
            o.update(embed=[json.loads(row["embed"])] if row["embed"] != "[]" else [],
                     tile=json.loads(row["tiles"]), base_iqa=row["base_iqa"])
            return o
        o = _encode(_decode(rel_path), _path(rel_path))
        host.update_file(rel_path, table="personal_iqa_cache", dont_write=True, commit=False,
                         defaults={"trained": 0},
                         set={"mtime": mtime, "key": key,
                              "embed": json.dumps(o["embed"][0] if o["embed"] else []),
                              "tiles": json.dumps(o["tile"]), "base_iqa": o["base_iqa"],
                              "more": json.dumps({k: o[k] for k in _MORE})})
        return o

    def _tag_names(rel_path):
        """! @brief A library file's tag names (each tag's last segment, suggestions too)
        from the tagging service; [] while it is off."""
        tg = host.get_service("tagging")
        if tg is None:
            return []
        try:
            return tg.leaves(rel_path, suggestions=True)
        except Exception as e:
            host.logger.warning(f"personal_iqa: tags of {rel_path}: {e}")
            return []

    ## @brief -- live parts (tags / faces / pose from where the app stores them) --
    def _live(db, rel_path, img=None):
        out = {k: [] for k in TOKEN_DIMS if k != "iqa"}
        out["tags"] = net.hash_tags([])
        proc = {"face": False, "pose": False, "tags": False}     # did a model run for this part?
        names = []                                               # tag strings for tag_text
        ext = bool(rel_path) and rel_path.startswith("ext:")
        fp = host.safe_path(host.media_dir, rel_path) if rel_path and not ext else None
        pose = None
        if ext:
            # dataset image: faces/pose live only in our cache, computed once below
            r = db.execute("SELECT extra FROM personal_iqa_cache WHERE rel_path=?", (rel_path,)).fetchone()
            if r and r["extra"]:
                ex = json.loads(r["extra"])
                out["face"], out["face_raw"], pose = ex.get("face") or [], ex.get("face_raw") or [], ex.get("pose")
                proc["face"], proc["pose"] = bool(ex.get("face_done")), bool(ex.get("pose_done"))
        elif rel_path:
            r = db.execute("SELECT COALESCE(face_done,0) fd, COALESCE(autotag_done,0) td "
                           "FROM files WHERE rel_path=?", (rel_path,)).fetchone()
            names = _tag_names(rel_path)
            if names:
                out["tags"] = net.hash_tags(names)
            proc["face"], proc["tags"] = bool(r and r["fd"]), bool(r and r["td"])
            # face_regions is the people module's table: no face tokens while it is off
            for r in db.execute("SELECT shape, cx, cy, w, h FROM face_regions WHERE rel_path=? AND shape IS NOT NULL "
                                "AND COALESCE(not_face,0)=0", (rel_path,)) if core.module_loaded("people") else ():
                out["face"].append(np.frombuffer(r["shape"], np.float32).tolist())
                out["face_raw"].append([float(r["cx"] or 0), float(r["cy"] or 0), float(r["w"] or 0), float(r["h"] or 0)])
            try:
                md = core.read_metadata(fp)
                pose = md.get("pose")
                proc["pose"] = pose is not None            # a pose dict with no people is still "ran"
                text = host.get_service("metadata").description.get(rel_path)
                if text:
                    names.append(text[:500])
            except Exception:
                pass
        need = not proc["face"] or not proc["pose"]
        if img is None and rel_path and need:
            try:
                img = _decode(rel_path)          # unscanned file: run the missing models on the fly
            except Exception:
                pass
        if img is not None and need:
            small = core.object_grouping.downscale_to_cap(img)
            if not proc["face"] and (fn := _cap("detect.faces")):        # no face scan yet: compute, don't store
                try:
                    boxes = fn(small) or []
                    if boxes:
                        _, _, shapes = core.embed_faces(small, boxes, want_shape=True)
                        for b, sh in zip(boxes, shapes):
                            if sh is not None:
                                out["face"].append(sh.tolist())
                                out["face_raw"].append([float(b.get(k, 0.0)) for k in ("cx", "cy", "w", "h")]
                                                       if isinstance(b, dict) else [float(x) for x in list(b)[:4]])
                    proc["face"] = True
                except Exception:
                    pass
            if not proc["pose"] and (fn := _cap("pose")):                  # follows the user's pose pick
                try:
                    pose = {"people": fn(small) or [], "provider": host.broker.selected_id("pose") or ""}
                    proc["pose"] = True
                except Exception:
                    pass
            if ext:
                host.update_file(table="personal_iqa_cache", where=("rel_path=?", (rel_path,)),
                                 dont_write=True, commit=False,
                                 set={"extra": json.dumps({"face": out["face"], "face_raw": out["face_raw"],
                                                           "pose": pose, "face_done": proc["face"],
                                                           "pose_done": proc["pose"]})})
        # Normalisation belongs to the pose side: pose.tokens dispatches to the
        # provider that made the skeleton (or the COCO default), so a new pose
        # model with an odd topology only has to ship its own tokens function.
        tok = host.get_service("pose.tokens")
        for t in (tok(pose) if tok and pose else []):
            out[t["kind"]].append(t["norm"])
            out[t["kind"] + "_raw"].append(t["raw"])
            out["bones"].append(t["bones"])
        out["_processed"] = proc
        out["_names"] = names
        return out

    def features(db, rel_path, mtime=None, img=None):
        """! @brief All tokens for one image. With rel_path: stored tags/faces/pose + cached encoder output;
        img (may be downscaled) only serves as a fallback for missing faces/pose."""
        o = _cached(db, rel_path, mtime) if rel_path else _encode(img)
        base_q = o["base_iqa"]
        s = _live(db, rel_path, img)
        s["_processed"].update(o.get("proc") or {})
        names = s.pop("_names") + (o.get("names") or [])
        s.update({k: o[k] for k in o if k not in ("base_iqa", "names", "proc", "box_texts")})
        t0 = time.perf_counter()
        s.update(iqa=[[float(base_q)]] if base_q is not None else [], tag_text=_tag_text(names),
                 box_tag=_box_tags(o.get("box_texts")))
        if "_ms" in s:
            s["_ms"]["tag_text"] = round((time.perf_counter() - t0) * 1000, 2)
        if names and not any(s["tags"]):
            s["tags"] = net.hash_tags(names)
        s["_base"] = base_q
        s["_missing"] = missing_parts(s, required())
        return s

    # -- checkpoint -------------------------------------------------------
    def _ckpt():
        return torch.load(ckpt_path, map_location="cpu") if os.path.exists(ckpt_path) else None

    def _load_model():
        ck = _ckpt()
        if not ck:
            return None
        m = net.Scorer(ck["dims"], ck["d"], ck["depth"]); m.load_state_dict(ck["state"], strict=False)
        return m.eval().to(model_registry.device())

    def _save(m, metrics, path=None):
        torch.save({"dims": m.dims, "d": m.d, "depth": m.depth, "metrics": metrics,
                    "state": m.cpu().state_dict()}, path or ckpt_path)
        if not path or path == ckpt_path:
            model_registry.unload(_KEY)
            state["metrics"] = metrics

    def _metrics():
        if state["metrics"] is None and _HAVE_TORCH:
            state["metrics"] = ((_ckpt() or {}).get("metrics")) or {}
        return state["metrics"] or {}

    def _available():
        mt = _metrics()
        return bool(mt) and mt.get("val_spearman", 0) > mt.get("base_spearman", 0)

    # -- training pass (background thread) --------------------------------
    def _mode_aug(feats, p=MODE_AUG_P):
        """! @brief Every vigorous sample is also shown as its simple-mode view some of the
        time, so the gate learns both modes from one extraction."""
        return net.simplify(feats) if (feats.get("mode") or [[0, 0]])[0][1] and random.random() < p else feats

    def _eval(model, samples, dev):
        model.eval(); pred = []
        with torch.no_grad():
            for i in range(0, len(samples), BATCH):
                f, mk, t = net.batch([s["feats"] for s in samples[i:i + BATCH]], model.dims, dev)
                pred += torch.sigmoid(model(f, mk, t)).tolist()
        y = [s["y"] for s in samples]
        base = [(s["feats"]["_base"], s["y"]) for s in samples if s["feats"]["_base"] is not None]
        mse = lambda a, b: float(np.mean((np.array(a) - np.array(b)) ** 2)) if a else None
        return {"n_val": len(samples), "val_mse": mse(pred, y), "val_spearman": net.spearman(pred, y),
                "base_mse": mse([b[0] for b in base], [b[1] for b in base]),
                "base_spearman": net.spearman([b[0] for b in base], [b[1] for b in base]) if base else 0.0}

    def _train():
        db = host.db()
        try:
            rs = host.get_service("rating")
            stars = rs.user_stars()
            rated, rp = rs.files_rated("f.rel_path")
            rows = [r for r in db.execute(
                "SELECT f.rel_path, f.mtime, c.trained, c.mtime cm, c.key "
                "FROM files f LEFT JOIN personal_iqa_cache c USING(rel_path) WHERE " + rated, rp)
                if r["rel_path"] in stars]
            if len(rows) < MIN_RATINGS:
                state["text"] = f"Personal IQA: need at least {MIN_RATINGS} rated images ({len(rows)} now)."; return
            key = _cache_key()
            train, val, skipped = [], [], {}
            for i, r in enumerate(rows):
                state["text"] = f"[Personal IQA] features {i+1}/{len(rows)}"
                try:
                    fe = features(db, r["rel_path"], r["mtime"])
                except Exception as e:
                    host.logger.warning(f"personal_iqa features {r['rel_path']}: {e}"); continue
                if fe["_missing"]:
                    for m in fe["_missing"]:
                        skipped[m] = skipped.get(m, 0) + 1
                    continue
                fresh = bool(r["trained"]) and r["cm"] == r["mtime"] and r["key"] == key
                s = {"rel": r["rel_path"], "feats": fe, "y": stars[r["rel_path"]] / 5.0, "seen": fresh}
                (val if _is_val(r["rel_path"]) else train).append(s)
                if i % 25 == 0: db.commit()
            db.commit()
            if not train or not val:
                state["text"] = ("Personal IQA: not enough complete images for a train/val split "
                                 f"(skipped for missing {skipped})."); return

            dev = model_registry.device()
            model = _load_model()
            size, d, depth = net.tier_for(len(rows), net.parse_sizes(host.config.get("personal_iqa_sizes")))
            dims = net.infer_dims(train, TOKEN_DIMS)
            pre = os.path.join(os.path.dirname(ckpt_path), f"scorer_{size}.pt")
            cur_size = (_metrics() or {}).get("size")
            if os.path.exists(pre) and (model is None or cur_size != size):
                # Tier changed and a pretrained model of the new size exists (Trainer > IQA /
                # train_pack): start from THAT, fresh, and refit on everything local rather
                # than growing the old one.
                state["text"] = f"[Personal IQA] switching to pretrained size '{size}' (D={d} depth={depth})"
                ck = torch.load(pre, map_location="cpu", weights_only=False)
                model = net.Scorer(ck["dims"], ck["d"], ck["depth"]); model.load_state_dict(ck["state"], strict=False)
                if set(dims) - set(model.dims):
                    model = model.grow(model.d, model.depth, dims=dims)
                model = model.to(dev)
                batch, epochs, rebuild = list(train), EPOCHS * 2, "pretrained:" + size
            else:
                # Only rebuild when the tier is BIGGER than the checkpoint and growing is
                # off; a pretrained (iqa_train) model larger than the tier is kept as is.
                rebuild = model is None or (d, depth) > (model.d, model.depth) and not host.config.get("personal_iqa_grow")
                if not rebuild and set(dims) - set(model.dims):      # new token types since the checkpoint
                    state["text"] = "[Personal IQA] new token types - adding projections"
                    model = model.grow(model.d, model.depth, dims=dims).to(dev)
            if rebuild is True:
                model = net.Scorer(dims, d, depth).to(dev)
                batch, epochs = list(train), EPOCHS * 2
            elif not rebuild:
                if (d, depth) != (model.d, model.depth):
                    state["text"] = f"[Personal IQA] growing to D={d} depth={depth}"
                    model = model.grow(max(d, model.d), max(depth, model.depth)).to(dev)
                new = [s for s in train if not s["seen"]]
                old = [s for s in train if s["seen"]]
                batch = new + random.sample(old, min(len(old), REPLAY_RATIO * max(len(new), 1)))
                epochs = EPOCHS

            opt = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=0.01)
            for ep in range(epochs):
                model.train(); random.shuffle(batch); tot = 0.0
                for i in range(0, len(batch), BATCH):
                    chunk = batch[i:i + BATCH]
                    f, mk, t = net.batch([_mode_aug(s["feats"]) for s in chunk], model.dims, dev)
                    y = torch.tensor([s["y"] for s in chunk], device=dev)
                    loss = torch.nn.functional.mse_loss(torch.sigmoid(model(f, mk, t)), y)
                    opt.zero_grad(); loss.backward(); opt.step(); tot += loss.item() * len(chunk)
                state["text"] = f"[Personal IQA] epoch {ep+1}/{epochs} train mse={tot/len(batch):.4f}"
            metrics = _eval(model, val, dev)
            metrics.update(n_train=len(batch), n_ratings=len(rows), d=model.d, depth=model.depth, size=size,
                           rebuilt=rebuild, trained_at=time.time(), skipped=skipped)
            _save(model, metrics)
            host.update_file(table="personal_iqa_cache", dont_write=True, set={"trained": 1},
                             where=("rel_path IN (%s)" % ",".join("?" * len(batch)),
                                    [s["rel"] for s in batch]))
            state["last"] = time.time()
            ok = metrics["val_spearman"] > metrics["base_spearman"]
            state["text"] = (f"Personal IQA: val spearman {metrics['val_spearman']:.3f} vs base "
                             f"{metrics['base_spearman']:.3f}, val mse {metrics['val_mse']:.4f} - "
                             + ("enabled" if ok else "NOT better than base yet; provider stays disabled"))
        except Exception as e:
            host.logger.error(f"personal_iqa train: {e}")
            state["text"] = f"Personal IQA: training failed - {e}"
        finally:
            core.db_close(); state["busy"] = False

    # -- service for iqa_train (pretraining from dataset folders) --------
    def _fit(train, val, d, depth, epochs=10, batch=BATCH, lr=LR, say=None, stop=None, size=None):
        """! @brief Fresh Scorer(d, depth) fitted on samples [{feats, y}], evaluated on val.
        Returns (model, metrics)."""
        dev = model_registry.device()
        model = net.Scorer(net.infer_dims(train, TOKEN_DIMS), d, depth).to(dev)
        opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=0.01)
        order = list(train)
        for ep in range(int(epochs)):
            model.train(); random.shuffle(order); tot = 0.0
            for i in range(0, len(order), batch):
                if stop is not None and stop.is_set():
                    raise RuntimeError("stopped")
                chunk = order[i:i + batch]
                f, mk, t = net.batch([_mode_aug(s["feats"]) for s in chunk], model.dims, dev)
                y = torch.tensor([s["y"] for s in chunk], device=dev)
                loss = torch.nn.functional.mse_loss(torch.sigmoid(model(f, mk, t)), y)
                opt.zero_grad(); loss.backward(); opt.step(); tot += loss.item() * len(chunk)
            if say:
                say(ep + 1, tot / max(1, len(order)))
        metrics = _eval(model, val, dev) if val else {}
        metrics.update(n_train=len(train), d=d, depth=depth, size=size, trained_at=time.time())
        return model, metrics

    host.provide_service("personal_iqa", {
        "features": features, "fit": _fit, "train": _train, "save": _save, "ckpt_path": ckpt_path,
        "ckpt_dir": os.path.dirname(ckpt_path), "metrics": _metrics,
        "reload": lambda: (model_registry.unload(_KEY), state.update(metrics=None)) and True,
        "sizes": lambda: net.parse_sizes(host.config.get("personal_iqa_sizes")),
        "required": required, "token_dims": TOKEN_DIMS, "infer_dims": net.infer_dims,
        "detectors": lambda: {"embed": bool(_cap("embed", host.config.get("personal_iqa_encoder"))),
                              "iqa": bool(_cap("iqa", host.config.get("personal_iqa_base") or None)),
                              "face": bool(_cap("detect.faces")), "pose": bool(_cap("pose")),
                              "detect": bool(_cap("detect")), "segment": bool(_cap("segment")),
                              "depth": bool(_cap("depth")), "tags": True},
        "count_params": net.count_params, "Scorer": net.Scorer, "batch": net.batch,
    })

    # -- iqa provider -----------------------------------------------------
    model_registry.register(_KEY, _load_model, cost_mb=400, gpu=model_registry.on_gpu())

    def _scorer():
        def run(img_bgr, *a, rel_path=None, **k):
            mdl = model_registry.acquire(_KEY)
            if mdl is None or img_bgr is None:
                return {"raw": None, "quality": None}
            db = host.db()
            mtime = None
            if rel_path:
                r = db.execute("SELECT mtime FROM files WHERE rel_path=?", (rel_path,)).fetchone()
                mtime = r["mtime"] if r else None
            fe = features(db, rel_path, mtime, img_bgr)
            db.commit()
            f, mk, t = net.batch([fe], mdl.dims, model_registry.device())
            with torch.no_grad():
                q = float(torch.sigmoid(mdl(f, mk, t)).item())
            return {"raw": q, "quality": q}
        return run

    def _iqa_options():
        return [{"value": p["id"], "label": p["label"]}
                for p in host.broker.providers_for("iqa") if p["id"] != "personal"]

    def _enc_options():
        return [{"value": "", "label": "(selected embedding model)"}] + \
               [{"value": p["id"], "label": p["label"]} for p in host.broker.providers_for("embed")]

    host.provide_model(
        "iqa", "personal", label="Personal (learned from my ratings)", family="personal_iqa",
        speed="balanced",
        note="Predicts your taste. Rate >=50 images, Retrain in Settings > Personal IQA; enabled once it beats the base model on validation.",
        loader=_scorer, available=_available,
        reason="not trained yet, or not better than the base IQA on validation - see Settings > Personal IQA",
        settings=[{"key": "personal_iqa_base", "label": "Base IQA model (feature)", "kind": "select", "options": _iqa_options},
                  {"key": "personal_iqa_encoder", "label": "Encoder for image/tiles", "kind": "select", "options": _enc_options},
                  {"key": "personal_iqa_grow", "label": "Grow (Net2Net) instead of rebuild on tier change (only when no pretrained size exists)", "kind": "toggle"},
                  {"key": "personal_iqa_mode", "label": "Detail mode", "kind": "select",
                   "options": lambda: [{"value": "auto", "label": "Auto (by detail level)"},
                                       {"value": "simple", "label": "Simple: foreground, 2x2 tiles, 3 objects"},
                                       {"value": "vigorous", "label": "Vigorous: 5x5 tiles, 16 objects, 10 regions"}]}],
        cost_mb=400, gpu=model_registry.on_gpu())

    # -- endpoints --------------------------------------------------------
    def api_train():
        if not _HAVE_TORCH:
            return jsonify({"success": False, "error": tr("msg.no_torch")})
        if state["busy"]:
            return jsonify({"success": False, "error": tr("msg.running")})
        state["busy"] = True; state["text"] = "[Personal IQA] starting..."
        threading.Thread(target=_train, daemon=True).start()
        return jsonify({"success": True, "message": tr("msg.started")})

    def api_status():
        n = len(host.get_service("rating").user_stars())
        size, d, depth = net.tier_for(n, net.parse_sizes(host.config.get("personal_iqa_sizes")))
        m = _metrics() or None
        pre = os.path.exists(os.path.join(os.path.dirname(ckpt_path), f"scorer_{size}.pt"))
        f = lambda x: "-" if x is None else "%.3f" % float(x)
        rows = [{"label": "User ratings", "value": f"{n} (min {MIN_RATINGS})"},
                {"label": "Tier", "value": f"{size} (D={d} depth={depth}, "
                 + ("pretrained ready)" if pre else f"no pretrained scorer_{size}.pt)")},
                {"label": "Model", "value": (f"D={m['d']} depth={m['depth']}, trained "
                 + time.strftime("%Y-%m-%d %H:%M", time.localtime(m["trained_at"]))) if m else "not trained yet"}]
        if m:
            rows.append({"label": f"Validation ({m['n_val']} imgs)",
                         "value": f"spearman {f(m['val_spearman'])} / base {f(m['base_spearman'])}, "
                                  f"mse {f(m['val_mse'])} / base {f(m['base_mse'])}"})
        rows.append({"label": "Provider", "value": "enabled (beats base IQA on validation)" if _available() else "disabled",
                     "tone": "ok" if _available() else "muted"})
        view = {"rows": rows, "busy": state["busy"],
                "list": ([{"text": "torch not installed", "tone": "danger"}] if not _HAVE_TORCH else [])
                        + ([{"text": state["text"]}] if state["text"] else [])}
        return jsonify({"success": True, "ratings": n, "min_ratings": MIN_RATINGS,
                        "tier": {"size": size, "d": d, "depth": depth, "pretrained": pre},
                        "metrics": m, "available": _available(), "busy": state["busy"],
                        "text": state["text"], "torch": _HAVE_TORCH, "view": view})

    host.add_route("/api/personal_iqa/status", api_status, feature="ai.iqa")
    host.add_route("/api/personal_iqa/train", api_train, methods=["POST"], feature="ai.iqa", level="write")
    host.add_settings_section("personal_iqa", "train", status_url="/api/personal_iqa/status", poll=2, feature="ai.iqa",
                              text="Learns your taste from your star ratings. Rate images, retrain, then pick "
                                   "\"Personal\" as the IQA model. Base model, encoder and grow/rebuild are set in "
                                   "the Models tab under the Personal provider.",
                              actions=[{"id": "retrain", "label": "Retrain", "url": "/api/personal_iqa/train", "variant": "primary"}])

    def _file_deleted(rel_path):
        host.update_file(rel_path, table="personal_iqa_cache", remove=True, dont_write=True)
    host.on("file.deleted", _file_deleted)
    host.logger.info("personal_iqa: registered iqa provider 'personal'")