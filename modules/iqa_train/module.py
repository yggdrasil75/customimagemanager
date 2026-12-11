"""! @file
@brief IQA-train module - the "IQA" sub-tab of the Trainer tab (a declared panel).
======================================================================
Off by default. Pretrains the Personal IQA scorer size series from
labelled datasets on disk (AVA and friends: folder + labels file), using
the personal_iqa module's own feature pipeline and cache, so the personal
Retrain later fine-tunes from a model that already knows what people in
general find good. Same shape as dedup_train: sizes table, benchmark,
per-size hold-out metrics, install the active size live.
"""
import os
import shutil

from flask import request, jsonify

from modules import ui_kit as ui
from optional_deps import optional_import

from . import build as bd

# the personal_iqa module's size table (it is in "requires"; its net needs torch)
_net, _ = optional_import("modules.personal_iqa.net", quiet=True)

MANIFEST = {
    "id":          "iqa_train",
    "name":        "IQA train (pretrain Personal IQA)",
    "version":     "1.0.0",
    "description": "Pretrain the Personal IQA scorer sizes from labelled datasets on disk "
                   "(AVA etc.). Project tooling; off by default.",
    "core":        False,
    "requires":    ["personal_iqa"],
    "pip":         ["torch"],
    "assets":      [],
    "default_enabled": False,
}


def register(host):
    def tr(key, **params):
        """! @brief This module's text `key` ("iqa_train.<key>" in locales/) in the request's language."""
        return host.core.t("iqa_train." + key, None, **params)

    host.register_feature("tab.iqa_train", "IQA train sub-tab (pretrain Personal IQA)",
                          section="ai_tooling", section_label="AI Tooling", default="write",
                          role_defaults={"viewer": "block"})
    host.add_config_key("iqa_train_datasets", default="", validate=lambda v: str(v or ""))
    host.add_settings_field(key="iqa_train_datasets", label="Datasets (one per line: folder labels_file)",
                            kind="textarea", pane="module",
                            help="Labels: AVA.txt or a name,score CSV.")

    svc = lambda: host.get_service("personal_iqa")

    def _sizes(text=None):
        s = svc()
        if text is not None and s and _net is not None:
            return _net.parse_sizes(text)
        return s["sizes"]() if s else {}

    def _installed():
        s = svc()
        d = s["ckpt_dir"] if s else ""
        return sorted(f[7:-3] for f in os.listdir(d) if f.startswith("scorer_") and f.endswith(".pt")) \
            if d and os.path.isdir(d) else []

    def _reload_live(active):
        host.set_config("iqa_train_active", active)
        s = svc()
        try:
            return bool(s and s["reload"]())
        except Exception as e:
            host.logger.warning(f"iqa_train: reload personal_iqa: {e}")
            return False

    bench_cache = {}           # size -> {params, ms_per_image_cpu, ms_per_image_gpu} (Bench)

    def _join_required(d):
        """! @brief Join a list of required packages into one text."""
        if isinstance(d.get("required"), list):
            d["required"] = ",".join(str(x) for x in d["required"])

    def api_status():
        s = svc()
        datasets = bd.parse_dataset_lines(host.config.get("iqa_train_datasets", ""))
        sizes = _sizes()
        try:
            n = int(host.db().execute("SELECT COUNT(*) FROM ratings WHERE user_stars IS NOT NULL").fetchone()[0])
            n_scored = int(host.db().execute("SELECT COUNT(*) FROM files WHERE tags LIKE '%score_up%'").fetchone()[0])
        except Exception:
            n = n_scored = 0
        return jsonify({"success": True, **{k: v for k, v in bd.progress.items()},
                        "available": bool(s), "sizes": sizes,
                        "sizes_text": host.config.get("personal_iqa_sizes") or (_net.sizes_text() if s and _net is not None else ""),
                        "datasets": [{"folder": f, "labels": l, "ok": bool(l and os.path.exists(l)) and os.path.isdir(f)}
                                     for f, l in datasets],
                        "datasets_text": host.config.get("iqa_train_datasets", ""),
                        "installed_sizes": _installed(), "active_size": host.config.get("iqa_train_active", ""),
                        "ckpt_dir": s["ckpt_dir"] if s else "", "ratings": n, "scored": n_scored,
                        "required": s["required"]() if s else [], "detectors": s["detectors"]() if s else {},
                        "metrics": s["metrics"]() if s else None})

    def api_bench():
        d = request.get_json(force=True, silent=True) or {}
        s = svc()
        if not s:
            return jsonify({"success": False, "error": tr("msg.needs_personal_iqa")})
        if bd.progress["running"]:
            return jsonify({"success": False, "error": tr("msg.build_running")})
        tbl = _sizes(d.get("sizes_text"))
        sizes = {z: tbl[z] for z in (d.get("sizes") or tbl) if z in tbl}
        res = bd.bench(s, sizes, batch=int(d.get("batch") or 64))
        for z, b in (res or {}).items():
            bench_cache.setdefault(z, {}).update(b)
        return jsonify({"success": True, "bench": res,
                        "message": tr("ui.benched", n=len(res or {})) if res else None})

    def api_build():
        d = request.get_json(force=True, silent=True) or {}
        if not svc():
            return jsonify({"success": False, "error": tr("msg.needs_personal_iqa")})
        _join_required(d)
        for key, cfg in (("datasets_text", "iqa_train_datasets"), ("sizes_text", "personal_iqa_sizes"),
                         ("required", "personal_iqa_required")):
            if d.get(key) is not None:
                host.set_config(cfg, str(d[key]), save=False)
        host.save_config()
        datasets = bd.parse_dataset_lines(host.config.get("iqa_train_datasets", ""))
        tbl = _sizes()
        sizes = {z: tbl[z] for z in (d.get("sizes") or []) if z in tbl}
        if not sizes:
            return jsonify({"success": False, "error": tr("msg.pick_size")})
        if not datasets and not d.get("use_ratings"):
            return jsonify({"success": False, "error": tr("msg.no_datasets")})
        started = bd.start(host, datasets=datasets, sizes=sizes, active=d.get("active"),
                           use_ratings=bool(d.get("use_ratings")), use_scores=bool(d.get("use_scores")),
                           max_images=int(d.get("max_images") or 100_000),
                           epochs=int(d.get("epochs") or 10), batch=int(d.get("batch") or 64),
                           lr=float(d.get("lr") or 1e-3), holdout=int(d.get("holdout") or 10),
                           install=bool(d.get("install", True)), on_installed=_reload_live)
        return jsonify({"success": started, "error": None if started else tr("msg.already_running")})

    def api_pack():
        d = request.get_json(force=True, silent=True) or {}
        if not svc():
            return jsonify({"success": False, "error": tr("msg.needs_personal_iqa")})
        _join_required(d)
        for key, cfg in (("datasets_text", "iqa_train_datasets"), ("required", "personal_iqa_required")):
            if d.get(key) is not None:
                host.set_config(cfg, str(d[key]), save=False)
        host.save_config()
        datasets = bd.parse_dataset_lines(host.config.get("iqa_train_datasets", ""))
        if not datasets and not d.get("use_ratings") and not d.get("use_scores"):
            return jsonify({"success": False, "error": tr("msg.no_datasets")})
        name = "".join(c for c in str(d.get("name") or "pack") if c.isalnum() or c in "-_") or "pack"
        started = bd.start(host, target=bd.pack, datasets=datasets, use_ratings=bool(d.get("use_ratings")),
                           use_scores=bool(d.get("use_scores")),
                           max_images=int(d.get("max_images") or 100_000), holdout=int(d.get("holdout") or 10),
                           name=name)
        return jsonify({"success": started, "error": None if started else tr("msg.already_running")})

    def api_activate():
        d = request.get_json(force=True, silent=True) or {}
        s = svc()
        z = str(d.get("size") or "")
        src = os.path.join(s["ckpt_dir"], f"scorer_{z}.pt") if s else ""
        if not z or not s or not os.path.exists(src):
            return jsonify({"success": False, "error": tr("msg.no_model", size=z)})
        shutil.copyfile(src, s["ckpt_path"])
        return jsonify({"success": _reload_live(z)})

    def api_stop():
        return jsonify({"success": True, "was_running": bd.stop()})

    host.add_route("/api/iqa_train/status", api_status, feature="tab.iqa_train")
    host.add_route("/api/iqa_train/bench", api_bench, methods=["POST"], feature="tab.iqa_train")
    host.add_route("/api/iqa_train/build", api_build, methods=["POST"], feature="tab.iqa_train")
    host.add_route("/api/iqa_train/pack", api_pack, methods=["POST"], feature="tab.iqa_train")
    host.add_route("/api/iqa_train/activate", api_activate, methods=["POST"], feature="tab.iqa_train")
    host.add_route("/api/iqa_train/stop", api_stop, methods=["POST"], feature="tab.iqa_train")
    # the UI: one declared panel, drawn by the web page (a Trainer sub-tab when that module
    # is on, else a left tab under More) and by the desktop app (a left tab)
    def T(key, **p):
        """! @brief A translated UI string."""
        return tr("ui." + key, **p)

    def f3(x):
        """! @brief A number with three decimals, or "-"."""
        return "-" if x is None else "{:.3f}".format(float(x))

    def fmt_n(n):
        """! @brief A count as a short text."""
        if n is None:
            return "-"
        return "{:.2f}M".format(n / 1e6) if n >= 1e6 else "{:.1f}k".format(n / 1e3) if n >= 1e3 else str(n)

    def view():
        """! @brief The IQA training panel view."""
        st = api_status().get_json()
        p = bd.progress
        running = bool(p.get("running"))
        sizes = st["sizes"] or {}
        last = p.get("last") or {}
        installed = st["installed_sizes"]
        m = st.get("metrics")
        lines = [
            T("live.scorer", what=T("live.trained", d=m["d"], depth=m["depth"], val=f3(m.get("val_spearman")),
                                    base=f3(m.get("base_spearman"))) if m and m.get("d") else T("live.not_trained")),
            T("live.installed", sizes=", ".join(installed) if installed else T("none"))
            + ("" if st["available"] else T("live.unavailable")),
            T("live.installs_to", dir=st["ckpt_dir"]),
        ]
        lines += ["{}: {} {}".format(T("ok") if d["ok"] else T("missing"), d["folder"], d["labels"] or T("no_labels"))
                  for d in st["datasets"]]
        det = st.get("detectors") or {}
        if det:
            lines.append(T("providers") + ", ".join("{} {}".format(k_, T("ok") if v else T("missing"))
                                                    for k_, v in det.items()))
        rows = []
        for z in sizes:
            b, r = bench_cache.get(z, {}), (last.get("sizes") or {}).get(z, {})
            if not (b.get("params") or r.get("params")):
                continue
            rows.append({"cells": [z, fmt_n(r.get("params") or b.get("params")),
                                   r.get("ms_per_image_cpu", b.get("ms_per_image_cpu", "-")),
                                   r.get("ms_per_image_gpu", b.get("ms_per_image_gpu", "-")),
                                   f3(r.get("val_spearman")), f3(r.get("base_spearman")),
                                   "-" if r.get("val_mse") is None else "{:.4f}".format(r["val_mse"]),
                                   r.get("final_loss", "-")],
                         "actions": [ui.row_action(T("activate"), url="/api/iqa_train/activate",
                                                   body={"size": z})] if z in installed else []})
        if running:
            losses = " ".join("{} {}".format(z, v) for z, v in (p.get("loss") or {}).items() if v is not None)
            state = T("phase", phase=p["phase"], done=p["images_done"], total=p["images_total"],
                      epoch=p["epoch"], epochs=p["epochs"]) + (T("phase_mse", losses=losses) if losses else "")
        else:
            state = T("stopped", error=p["error"]) if p.get("error") else T("idle")
        series = {}
        for x, z, y in p.get("history") or []:
            series.setdefault(z, []).append([x, y])
        report = [T("last.none")] if not last else [
            T("last.ok", seconds=last.get("seconds") or "?", images=last.get("images"), active=last.get("active"))
            if last.get("ok") else T("last.failed", error=last.get("error") or "failed")]
        for z, r in (last.get("sizes") or {}).items():
            if r.get("n_val"):
                report.append("  " + T("last.size", size=z, n=r["n_val"], val=f3(r.get("val_spearman")),
                                       base=f3(r.get("base_spearman")), mse=f3(r.get("val_mse")),
                                       base_mse=f3(r.get("base_mse"))))
        if last.get("written"):
            report.append("  " + T("last.wrote") + " " + ", ".join(last["written"]))
        size_opts = [[z, "{} ({})".format(z, fmt_n(bench_cache.get(z, {}).get("params")))
                      if bench_cache.get(z, {}).get("params") else z] for z in sizes]
        return {
            "state": state, "state_tone": "warn" if running else ("danger" if p.get("error") else None),
            "lines": lines, "busy": running,
            "disabled": (["build", "pack", "bench"] if running or not st["available"] else []) + ([] if running else ["stop"]),
            "progress": {"done": p["images_done"], "total": p["images_total"]} if running and p["images_total"] else None,
            "table": {"head": [T("col.size"), T("col.params"), T("col.cpu"), T("col.gpu"), T("col.spearman"),
                               T("col.base"), T("col.mse"), T("col.loss")], "rows": rows} if rows else None,
            "chart": {"series": [{"name": z, "points": pts} for z, pts in series.items()], "x_label": T("epoch")}
            if any(len(v) > 1 for v in series.values()) else None,
            "pre": report + [""] + list(p.get("log") or [])[-40:],
            "options": {"sizes": size_opts},
            "forms": {"build": {"values": {"sizes_text": st["sizes_text"], "datasets_text": st["datasets_text"],
                                           "required": list(st["required"] or []),
                                           "active": st["active_size"] if st["active_size"] in sizes
                                           else next(iter(sizes), "")}}},
        }

    def sizes_from_text(values, changed):
        """! @brief The size table edited: its sizes become the choices (nothing saved yet)."""
        tbl = _sizes(values.get("sizes_text")) if values.get("sizes_text") else _sizes()
        return {"options": {"sizes": [[z, z] for z in tbl]}}

    host.add_panel("iqa_train", "IQA", place="in:trainer|left:tools", feature="tab.iqa_train", blocks=[
        ui.text("Dataset images run through the personal scorer's feature pipeline (embeddings, faces, pose, "
                "base IQA, tags) and are cached; each ticked size is trained on them and scored on a hold-out "
                "against the base IQA. The active size becomes the personal scorer, and Retrain fine-tunes it "
                "on your star ratings.", id="intro"),
        ui.status(view, id="live", poll=2),
        ui.form("build", [
            ui.field("sizes_text", "Size table (one per line: name d depth)", "textarea", rows=4,
                     help="d = transformer width (multiple of 8), depth = encoder blocks. Blank = the defaults."),
            ui.field("sizes", "Sizes to train", "checks", options_from="sizes"),
            ui.field("active", "Active size", "select", options_from="sizes",
                     help="Which trained size becomes the Personal IQA provider's model."),
            ui.field("datasets_text", "Datasets (one per line: folder labels_file)", "textarea", rows=3,
                     placeholder="/data/AVA/images /data/AVA/AVA.txt"),
            ui.field("use_ratings", "Also use this library's star ratings", "toggle"),
            ui.field("use_scores", "Also use score_up / score_down / views tags", "toggle"),
            ui.field("required", "Required data", "checks",
                     options=[["embed", "embed"], ["iqa", "base IQA"], ["face", "face"], ["pose", "pose"],
                              ["tags", "tags"]], default=["embed", "iqa", "face", "pose"]),
            ui.field("max_images", "Max images", "number", default=100000, min=20, group="Training"),
            ui.field("epochs", "Epochs", "number", default=10, min=1, group="Training"),
            ui.field("batch", "Batch", "number", default=64, min=4, group="Training"),
            ui.field("lr", "Learning rate", "number", default=0.001, step=0.0001, min=0, group="Training"),
            ui.field("holdout", "Hold-out %", "number", default=10, min=1, max=50, group="Training"),
            ui.field("install", "Install the active size when done", "toggle", default=True, group="Training"),
        ], fields_url=sizes_from_text, depends=["sizes_text"], actions=[
            ui.action("build", "Build", url="/api/iqa_train/build", variant="primary"),
            ui.action("pack", "Pack", url="/api/iqa_train/pack", ask={"label": "Pack name", "field": "name",
                                                                       "default": "pack"}),
            ui.action("bench", "Bench", url="/api/iqa_train/bench",
                      title="Params and ms per image per size, without training"),
            ui.action("stop", "Stop", url="/api/iqa_train/stop", variant="danger"),
        ]),
    ])
    host.logger.info("iqa_train: registered (declared panel + build routes)")