"""! @file
@brief Pretrain the Personal IQA scorer size series from labelled datasets on disk.
======================================================================
Datasets are folders of images plus a labels file (AVA.txt vote histograms,
or any CSV/TSV of "filename,score"). Each image goes through the same
feature pipeline the personal scorer uses live (encoder embed + tiles,
objects, regions/depth, faces, pose, style/EXIF, base IQA, tags), cached in personal_iqa_cache under
"ext:<path>" so a rerun only pays for new images. Images missing any
REQUIRED part (personal_iqa_required, default embed+iqa+face+pose) are
skipped and counted per reason: the scorer is meant to learn proportions,
expression and view together, not just sharpness. Optionally the library's
own star ratings are mixed in. Every selected size (d x depth, see the
personal_iqa_sizes setting) is fitted on the same samples, scored on a
hash-split hold-out (MSE + Spearman, against the base IQA) and benchmarked
(params, ms per image on CPU / GPU). Outputs: models/personal_iqa/iqa/
scorer_<size>.pt per size and scorer.pt = the active size, which the
personal provider reloads at once; the personal Retrain then fine-tunes
from it (it never shrinks a larger pretrained model).

pack(): the same feature pass, but instead of training it writes one
self-contained .pt (samples + labels + token dims + the per-stage ms
profile) that train_pack.py can train anywhere torch runs - a rented GPU
box needs the pack and net.py, not the library, the models or the app.
"""
import csv
import os
import threading
import time
import zlib

import numpy as np

import model_registry
from optional_deps import optional_import

from . import scores as sc

torch, _HAVE_TORCH = optional_import("torch")

IMG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".jxl", ".avif"}
VAL_PCT = 10

_lock = threading.Lock()
_stop = threading.Event()
progress = {"running": False, "phase": "", "images_total": 0, "images_done": 0, "epoch": 0, "epochs": 0,
            "loss": {}, "started": 0.0, "last": None, "error": None,
            "log": [], "history": []}   # log: last 200 status lines; history: [[step, size, loss]...]


def _say(host, msg):
    host.set_status("IQA train: " + msg)
    host.logger.info("iqa_train: " + msg)
    progress["log"] = (progress["log"] + [f"{time.strftime('%H:%M:%S')} {msg}"])[-200:]


def parse_dataset_lines(text):
    """! @brief "<folder> <labels file>" per line (labels optional when the folder holds
    labels.csv / AVA.txt). Returns [(folder, labels_path)]."""
    out = []
    for line in str(text or "").splitlines():
        parts = [p for p in line.replace("|", " ").split() if p]
        if not parts or parts[0].startswith("#"):
            continue
        folder = os.path.expanduser(parts[0])
        labels = os.path.expanduser(parts[1]) if len(parts) > 1 else None
        if labels is None:
            for cand in ("labels.csv", "labels.txt", "AVA.txt", "ava.txt"):
                if os.path.exists(os.path.join(folder, cand)):
                    labels = os.path.join(folder, cand); break
        out.append((folder, labels))
    return out


def _index_images(folder):
    """! @brief basename-without-extension -> path, and basename -> path, for label lookup."""
    idx = {}
    for dp, _dn, fns in os.walk(folder):
        for fn in fns:
            if os.path.splitext(fn)[1].lower() in IMG_EXTS:
                p = os.path.join(dp, fn)
                idx.setdefault(fn, p)
                idx.setdefault(os.path.splitext(fn)[0], p)
    return idx


def read_labels(folder, labels_path):
    """! @brief (path, score 0..1) pairs. AVA.txt rows are "idx image_id v1..v10 ..." (mean of
    the 1..10 histogram / 10); a CSV whose header has score_up/score_down/views
    (and optionally source) is engagement data -> scores.estimate; anything
    else is "name,score" CSV/TSV with an optional header. Scores > 1 are taken
    as 1..10 (/10), > 10 as /100."""
    if not labels_path or not os.path.exists(labels_path):
        return []
    idx = _index_images(folder)
    rows = []
    with open(labels_path, encoding="utf-8", errors="replace") as f:
        sample = f.read(4096); f.seek(0)
        ava = all(len(l.split()) >= 12 and l.split()[2].isdigit() for l in sample.splitlines()[:5] if l.strip())
        head = [h.strip().lower() for h in sample.splitlines()[0].replace("\t", ",").split(",")] if sample else []
        if "score_up" in head:
            ers = []
            for p in csv.DictReader(f, delimiter="\t" if "\t" in sample else ","):
                p = {k.strip().lower(): v for k, v in p.items() if k}
                r = sc.parse_tags(f"{k}: {v}" for k, v in p.items() if v and k in sc._KEYS)
                if sc.usable(r):
                    ers.append({"key": p.get("name") or p.get("file") or p.get("image") or next(iter(p.values())), **r})
            rows = list(sc.estimate(ers).items())
        elif ava:
            for l in f:
                p = l.split()
                if len(p) < 12:
                    continue
                votes = np.array([float(x) for x in p[2:12]])
                if votes.sum() <= 0:
                    continue
                rows.append((p[1], float((votes * np.arange(1, 11)).sum() / votes.sum())))
        else:
            for p in csv.reader(f, delimiter="\t" if "\t" in sample else ","):
                if len(p) < 2:
                    continue
                try:
                    rows.append((p[0].strip(), float(p[1])))
                except ValueError:
                    continue                      # header
    if not rows:
        return []
    mx = max(s for _, s in rows)
    div = 100.0 if mx > 10 else 10.0 if mx > 1 else 1.0    # ponytail: scale guessed from the max
    out = []
    for name, s in rows:
        direct = os.path.join(folder, os.path.normpath(name))   # relative path first: LIVE etc. reuse basenames per subfolder
        p = (direct if os.path.isfile(direct) else None) or idx.get(name) or idx.get(os.path.basename(name)) \
            or idx.get(os.path.splitext(os.path.basename(name))[0])
        if p:
            out.append((p, min(1.0, max(0.0, s / div))))
    return out


def _is_val(key):
    return zlib.crc32(key.encode()) % 100 < VAL_PCT


def bench(svc, sizes, embed_dim=512, batch=64):
    """! @brief Untrained speed-vs-parameters per size (params without torch; timings with)."""
    dims = {"embed": embed_dim, "tile": embed_dim, "object": embed_dim, "region": embed_dim,
            "tag_text": embed_dim, **svc["token_dims"]}
    out = {}
    for name, sp in sizes.items():
        row = {"d": sp["d"], "depth": sp["depth"], "params": svc["count_params"](dims, sp["d"], sp["depth"])}
        try:
            if not _HAVE_TORCH:
                raise ImportError("torch is not installed")
            sample = {k: [[0.1] * n] for k, n in dims.items()}
            sample.update(tile=[[0.1] * embed_dim] * 9, tags=[1, 2, 3] + [0] * 29)
            for dev, key in (("cpu", "ms_per_image_cpu"), (model_registry.device(), "ms_per_image_gpu")):
                if dev == "cpu" and key == "ms_per_image_gpu":
                    continue
                m = svc["Scorer"](dims, sp["d"], sp["depth"]).to(dev).eval()
                n = 1 if dev == "cpu" else batch
                f, mk, t = svc["batch"]([sample] * n, dims, dev)
                with torch.no_grad():
                    m(f, mk, t)
                    if dev == "cuda":
                        torch.cuda.synchronize()
                    t0 = time.perf_counter()
                    for _ in range(5):
                        m(f, mk, t)
                    if dev == "cuda":
                        torch.cuda.synchronize()
                row[key] = round((time.perf_counter() - t0) / 5 / n * 1000, 3)
        except Exception:
            pass
        out[name] = row
    return out


def score_candidates(host, db):
    """! @brief Library files that may carry score_up tags and have no user rating: the
    free-text match of "score_up" (the tagging module's tag-name match among them; a
    superset, checked per file by scored_from_tags). [] while tagging is off."""
    if host.get_service("tagging") is None:
        return []
    sqls, params = host.text_match_clauses("score_up")
    if not sqls:
        return []
    return [r[0] for r in db.execute(
        "SELECT rel_path FROM files WHERE (" + " OR ".join(sqls) + ") AND rel_path NOT IN "
        "(SELECT rel_path FROM ratings WHERE user_stars IS NOT NULL)", params).fetchall()]


def scored_from_tags(host, db):
    """! @brief Library files whose tags carry score_up / score_down / views (/ source)
    -> [(rel_path, rating)] via scores.estimate. Rated files are left to the
    ratings table. Tags come from the tagging service (none while it is off)."""
    tg = host.get_service("tagging")
    ers = []
    for rel in score_candidates(host, db):
        try:
            names = []
            for t in tg.get(rel):
                p = tg.parse(t.get("tag") or "")
                if p and p.get("path"):
                    names.append(p["path"][-1])
        except Exception:
            continue
        e = sc.parse_tags(names)
        if sc.usable(e):
            ers.append({"key": rel, **e})
    return list(sc.estimate(ers).items())


def collect(host, db, svc, datasets, use_ratings, max_images, summary, use_scores=False):
    """! @brief Labels -> features for every labelled image (cache-first). Fills
    summary[datasets/skipped/images/profile] and returns (train, val) sample
    lists [{key, feats, y}]. profile: per-stage ms over images computed this
    run (cache hits carry no timing), so the slow stage is visible."""
    labelled = []
    for folder, labels in datasets:
        rows = read_labels(folder, labels)
        summary["datasets"][folder] = len(rows)
        labelled += [("ext:" + p, y) for p, y in rows]
    if use_ratings:
        for r in db.execute("SELECT rel_path, user_stars FROM ratings WHERE user_stars IS NOT NULL").fetchall():
            labelled.append((r["rel_path"], r["user_stars"] / 5.0))
    if use_scores:
        scored = scored_from_tags(host, db)
        summary["datasets"]["library score_up/views tags"] = len(scored)
        labelled += scored
    if not labelled:
        raise RuntimeError("no labelled images (check the dataset lines and labels files)")
    labelled = labelled[:int(max_images)]
    progress.update(images_total=len(labelled), phase="features")
    train, val = [], []
    prof = summary.setdefault("profile", {"images_computed": 0, "images_cached": 0, "ms": {}})
    t_all = time.perf_counter()
    for i, (key, y) in enumerate(labelled):
        if _stop.is_set():
            raise RuntimeError("stopped")
        try:
            if key.startswith("ext:"):
                mtime = os.stat(key[4:]).st_mtime
            else:
                r = db.execute("SELECT mtime FROM files WHERE rel_path=?", (key,)).fetchone()
                mtime = r["mtime"] if r else None
            fe = svc["features"](db, key, mtime)
        except Exception as e:
            host.logger.warning(f"iqa_train features {key}: {e}"); continue
        ms = fe.pop("_ms", None)
        if ms:
            prof["images_computed"] += 1
            for k, v in ms.items():
                prof["ms"][k] = prof["ms"].get(k, 0.0) + v
        else:
            prof["images_cached"] += 1
        if fe.get("_missing"):
            for m in fe["_missing"]:
                summary["skipped"][m] = summary["skipped"].get(m, 0) + 1
            continue
        (val if _is_val(key) else train).append({"key": key, "feats": fe, "y": y})
        if i % 25 == 0:
            db.commit(); progress["images_done"] = i
            _say(host, f"features {i}/{len(labelled)}")
    db.commit()
    progress["images_done"] = len(labelled)
    summary["images"] = len(train)
    prof["wall_s"] = round(time.perf_counter() - t_all, 1)
    n = max(1, prof["images_computed"])
    prof["ms_per_image"] = {k: round(v / n, 2) for k, v in prof["ms"].items()}
    prof["ms"] = round(sum(prof["ms"].values()) / n, 2)
    return train, val


def pack(host, datasets, use_ratings=False, max_images=100_000, holdout=VAL_PCT, name="pack", use_scores=False):
    """! @brief Blocking. Feature pass only; writes <ckpt_dir>/packs/<name>.pt for train_pack.py.
    Samples keep every token list and y; dims are inferred so the pack is self-describing."""
    if not _lock.acquire(blocking=False):
        return {"ok": False, "error": "a build is already running"}
    svc = host.get_service("personal_iqa")
    if not svc:
        _lock.release()
        return {"ok": False, "error": "personal_iqa module (and torch) required"}
    _stop.clear()
    global VAL_PCT
    VAL_PCT = int(holdout)
    progress.update(running=True, phase="reading labels", images_total=0, images_done=0, epoch=0, epochs=0,
                    loss={}, started=time.time(), error=None, log=[], history=[])
    summary = {"ok": False, "images": 0, "datasets": {}, "skipped": {}, "required": list(svc["required"]()),
               "sizes": {}}
    db = host.db()
    try:
        if not _HAVE_TORCH:
            raise ImportError("torch is not installed")
        train, val = collect(host, db, svc, datasets, use_ratings, max_images, summary, use_scores)
        if not train:
            raise RuntimeError(f"no complete images; skipped for missing {summary['skipped']}")
        progress["phase"] = "writing"
        strip = lambda fe: {k: v for k, v in fe.items() if not k.startswith("_")} | {"base": fe.get("_base")}
        out = {"version": 1, "created": time.time(), "val_pct": VAL_PCT, "token_dims": dict(svc["token_dims"]),
               "dims": svc["infer_dims"](train, svc["token_dims"]), "profile": summary["profile"],
               "required": summary["required"], "detectors": svc["detectors"](),
               "train": [{"key": s["key"], "y": s["y"], "feats": strip(s["feats"])} for s in train],
               "val": [{"key": s["key"], "y": s["y"], "feats": strip(s["feats"])} for s in val]}
        d = os.path.join(svc["ckpt_dir"], "packs"); os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{name}.pt")
        torch.save(out, path)
        summary.update(ok=True, path=path, n_train=len(train), n_val=len(val), dims=out["dims"],
                       bytes=os.path.getsize(path), seconds=round(time.time() - progress["started"]))
        p = summary["profile"]
        _say(host, f"pack written: {path} ({len(train)}+{len(val)} images, {summary['bytes'] // 2**20} MB); "
                   f"features {p['ms']} ms/image over {p['images_computed']} computed "
                   f"({p['images_cached']} cached): {p['ms_per_image']}")
        return summary
    except Exception as e:
        summary["error"] = str(e); progress["error"] = str(e)
        _say(host, "stopped" if str(e) == "stopped" else f"failed: {e}")
        if str(e) != "stopped":
            host.logger.error(f"iqa_train pack: {e}")
        return summary
    finally:
        try:
            host.core.db_close()
        except Exception:
            pass
        progress.update(running=False, phase="idle", last=summary)
        _lock.release()


def build(host, datasets, sizes, active=None, use_ratings=False, max_images=100_000, epochs=10,
          batch=64, lr=1e-3, holdout=VAL_PCT, install=True, on_installed=None, use_scores=False):
    """! @brief Blocking. datasets: [(folder, labels_path)]; sizes: {name: {d, depth}}."""
    if not _lock.acquire(blocking=False):
        return {"ok": False, "error": "a build is already running"}
    svc = host.get_service("personal_iqa")
    if not svc:
        _lock.release()
        return {"ok": False, "error": "personal_iqa module (and torch) required"}
    _stop.clear()
    global VAL_PCT
    VAL_PCT = int(holdout)
    progress.update(running=True, phase="reading labels", images_total=0, images_done=0, epoch=0,
                    epochs=int(epochs), loss={}, started=time.time(), error=None, log=[], history=[])
    sizes = dict(sizes)
    active = active if active in sizes else list(sizes)[-1]
    summary = {"ok": False, "images": 0, "sizes": {z: {} for z in sizes}, "active": active, "datasets": {},
               "skipped": {}, "required": list(svc["required"]())}
    det = svc["detectors"]()
    off = [r for r in summary["required"] if r in det and not det[r]]
    if off:
        _lock.release()
        return {"ok": False, "error": f"no provider for required data: {', '.join(off)} "
                                      "(enable a face / pose / embed / IQA model first)"}
    db = host.db()
    try:
        train, val = collect(host, db, svc, datasets, use_ratings, max_images, summary, use_scores)
        if not train:
            raise RuntimeError(f"no complete images; skipped for missing {summary['skipped']}")

        progress["phase"] = "training"
        models = {}
        for z, sp in sizes.items():
            progress["loss"][z] = None
            def say(ep, loss, z=z):
                progress["epoch"] = ep; progress["loss"][z] = round(loss, 4)
                progress["history"] = (progress["history"] + [[ep, z, round(loss, 5)]])[-5000:]
                _say(host, f"{z} epoch {ep}/{epochs} train mse {loss:.4f}")
            m, metrics = svc["fit"](train, val, sp["d"], sp["depth"], epochs=int(epochs), batch=int(batch),
                                    lr=float(lr), say=say, stop=_stop, size=z)
            models[z] = m
            row = summary["sizes"][z]
            row.update(metrics)
            row["params"] = sum(p.numel() for p in m.parameters())
            row["final_loss"] = progress["loss"][z]

        progress["phase"] = "benchmarking"
        _say(host, "benchmarking...")
        embed_dim = len(train[0]["feats"]["embed"][0]) if train[0]["feats"]["embed"] else 1
        for z, b in bench(svc, sizes, embed_dim, batch=int(batch)).items():
            summary["sizes"][z].update({k: v for k, v in b.items() if k.startswith("ms_")})

        progress["phase"] = "writing"
        _say(host, "writing models...")
        written = []
        if install:
            for z, m in models.items():
                p = os.path.join(svc["ckpt_dir"], f"scorer_{z}.pt")
                svc["save"](m, summary["sizes"][z], p); written.append(p)
                if z == active:
                    svc["save"](m, summary["sizes"][z]); written.append(svc["ckpt_path"])
        summary["written"] = written
        summary["ok"] = bool(written) or not install
        summary["installed"] = bool(install and written and on_installed and on_installed(active))
        summary["seconds"] = round(time.time() - progress["started"])
        accs = " ".join(f"{z} {r.get('val_spearman', 0):.3f}" for z, r in summary["sizes"].items())
        p = summary["profile"]
        _say(host, f"features {p['ms']} ms/image over {p['images_computed']} computed: {p['ms_per_image']}")
        _say(host, f"done in {summary['seconds']} s: {summary['images']} images (skipped {summary['skipped']}); "
                   f"val spearman {accs}"
                   f" (base {next(iter(summary['sizes'].values())).get('base_spearman', 0):.3f}); active {active}")
        return summary
    except Exception as e:
        summary["error"] = str(e)
        progress["error"] = str(e)
        _say(host, "stopped" if str(e) == "stopped" else f"failed: {e}")
        if str(e) != "stopped":
            host.logger.error(f"iqa_train: {e}")
        return summary
    finally:
        try:
            host.core.db_close()
        except Exception:
            pass
        progress.update(running=False, phase="idle", last=summary)
        _lock.release()


def start(host, target=None, **kw):
    if progress["running"]:
        return False
    threading.Thread(target=target or build, args=(host,), kwargs=kw, daemon=True, name="iqa-train").start()
    return True


def stop():
    _stop.set()
    return progress["running"]