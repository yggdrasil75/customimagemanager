"""! @file
@brief Datasets fetcher module.
======================================================================
Registers a "datasets" FETCHER into the fetch module's registry and a
Settings > Datasets tab. Closed zoos (pyiqa's IQA benchmark mirror, the
dataset YAMLs shipped with the installed ultralytics) are one-click
downloads there; open-ended hosts take a link (Hugging Face, Kaggle,
Zenodo, or any archive URL). See ds.py for the target grammar.

Nothing goes into the library: a dataset lands in <media>/.datasets/<name>/
(a dot folder, so the library scan skips it), archives are extracted,
parquet image columns are written out as files, and labels become
<name>/labels.csv. The folder is then added to the Dedup trainer's dataset
folders and, when it has labels, to the IQA trainer's datasets, so both
pretrainers pick it up on their next build.
"""
import os

from common import clean_api_key
from flask import jsonify, request
from modules import ui_kit as ui
from werkzeug.utils import secure_filename

from . import ds

MANIFEST = {
    "id":          "datasets",
    "name":        "Datasets fetcher",
    "version":     "1.1.2",
    "description": "Download training datasets (pyiqa, ultralytics, Hugging Face, Kaggle, Zenodo, "
                   "URLs) for the dedup and IQA trainers.",
    "core":        False,
    "requires":    ["fetch"],
    "pip":         [],
    "pip_optional": ["pyarrow", "cryptography"],
    "assets":      [],
    "default_enabled": False,
}


def _add_line(text, line, folder):
    """! @brief Append line to a newline list unless a line for folder is already there."""
    lines = [l for l in str(text or "").splitlines() if l.strip()]
    if any(l.split()[0] == folder for l in lines):
        lines = [line if l.split()[0] == folder else l for l in lines]
    else:
        lines.append(line)
    return "\n".join(lines)


def _have(root):
    """! @brief The datasets on disk whose last fetch succeeded, by folder name."""
    return sorted(d for d in os.listdir(root) if ds.complete(os.path.join(root, d))) if os.path.isdir(root) else []


def register(host):
    fetch = host.get_service("fetch")
    if fetch is None:
        host.logger.info("datasets: fetch service unavailable; not registering")
        return
    cfg = host.config
    root = os.path.join(host.media_dir, ".datasets")

    host.add_settings_tab("datasets", "Datasets", icon="\U0001F4E6")
    for key, label, help_ in (
            ("datasets_hf_token", "Hugging Face token", "Only needed for gated or private Hugging Face datasets."),
            ("datasets_kaggle_user", "Kaggle username", "Kaggle downloads need your username + API key "
                                                        "(kaggle.com > Settings > API)."),
            ("datasets_kaggle_key", "Kaggle API key", None)):
        secret = key != "datasets_kaggle_user"
        host.add_config_key(key, default="", secret=secret,
                            validate=clean_api_key if secret else lambda v: str(v or "").strip())
        host.add_settings_field(key=key, label=label, kind="text", pane="datasets", help=help_)

    def _creds():
        return {"hf": cfg.get("datasets_hf_token"), "kaggle_user": cfg.get("datasets_kaggle_user"),
                "kaggle_key": cfg.get("datasets_kaggle_key")}

    def _say(msg):
        host.set_status("Datasets: " + msg)

    def _register_dataset(folder, labels):
        host.set_config("dedup_train_folders",
                        _add_line(cfg.get("dedup_train_folders"), folder, folder), save=False)
        if labels:
            host.set_config("iqa_train_datasets",
                            _add_line(cfg.get("iqa_train_datasets"), f"{folder} {labels}", folder),
                            save=False)
        host.save_config()

    def _fetch(target, tmpdir, on_file=None):
        spec = ds.parse_target(target)
        name = secure_filename(spec["name"]) or "dataset"
        dest = os.path.join(root, name)
        _say(f"fetching {name}...")
        labels = None
        gen = ds.fetch(spec, dest, creds=_creds())
        try:
            while True:
                next(gen)
                yield "", {}                          # lets the queue worker cancel between chunks
        except StopIteration as done:
            labels = done.value
        n = sum(1 for _dp, _dn, fns in os.walk(dest) for f in fns
                if os.path.splitext(f)[1].lower() in ds.IMG_EXTS)
        _register_dataset(dest, labels)
        _say(f"{name}: {n} images" + (f", labels {os.path.basename(labels)}" if labels else ", no labels")
             + " (added to the trainers' dataset lists)")

    fetch.register({
        "id": "datasets", "label": "Datasets",
        "available": lambda: True,
        "handles": lambda t: bool(t) and t.strip().lower().startswith(ds.PREFIX),
        "target_key": lambda t: "dataset:" + ds.host_of(ds.parse_target(t)),
        "fetch": _fetch,
    })

    def api_zoo():
        have = _have(root)
        return jsonify({"success": True, "zoos": ds.zoo(), "have": have, "root": root})

    host.add_route("/api/datasets/zoo", api_zoo, endpoint="datasets_zoo", feature="fetch")
    _declare_ui(host, fetch, root)
    host.logger.info("datasets: registered fetcher + Settings > Datasets")


def _declare_ui(host, fetch, root):
    """! @brief Settings > Datasets content, declared (no script ships): a box for links,
    the zoos with Download / Re-fetch per dataset, and this fetcher's rows of the queue."""
    def T(key, **p):
        """! @brief A translated UI string."""
        return host.core.t("datasets.ui." + key, None, **p)

    def queue(targets):
        """! @brief Queue dataset targets on the fetch queue."""
        targets = [t if t.lower().startswith(ds.PREFIX) else ds.PREFIX + t for t in targets]
        n = sum(fetch.enqueue(t, "", "datasets") for t in targets)
        return {"message": T("queued.{}".format("one" if n == 1 else "other"), n=n)}

    def from_links(body):
        """! @brief Queue the links typed into the form, one per line."""
        lines = [l.strip() for l in str(body.get("links") or "").splitlines() if l.strip()]
        if not lines:
            return {"success": False, "error": T("enter_link")}
        return queue(lines)

    def intro():
        """! @brief The intro line naming the dataset folder."""
        return {"lines": [T("intro", dir=root)]}

    def zoos():
        """! @brief A collapsible group per zoo (the first open), as the tab drew them:
        each dataset with Download / Re-fetch and a mark when it is on disk."""
        have = _have(root)
        sections = []
        for z in ds.zoo():
            rows = [{"cells": [it["label"], T("downloaded") if it["name"] in have else ""],
                     "actions": [ui.row_action(T("refetch") if it["name"] in have else T("download"),
                                               url="/api/datasets/queue", body={"target": it["target"]},
                                               title=it["target"])]} for it in z["items"]]
            sections.append({"title": z["label"], "open": z.get("id") == "pyiqa",
                             "note": "({}{})".format(len(z["items"]), T("labelled") if z.get("labelled") else T("unlabelled")),
                             "view": {"table": {"rows": rows}} if rows else {"note": T("unavailable")}})
        return {"sections": sections}

    def queued():
        """! @brief The datasets on the fetch queue, newest first."""
        rows = host.db().execute("SELECT * FROM fetch_queue WHERE fetcher='datasets' ORDER BY id DESC LIMIT 50"
                                 ).fetchall()
        busy = any(r["status"] in ("pending", "downloading") for r in rows)
        tone = {"error": "danger", "done": "ok", "downloading": "warn"}
        return {"items": [{"title": r["target"], "badge": r["status"], "badge_tone": tone.get(r["status"], "muted"),
                           "lines": [{"text": r["error"], "tone": "danger"}] if r["error"] else [],
                           "progress": {"done": r["downloaded"] or 0, "total": r["total"]} if r["total"] else None}
                          for r in rows],
                "empty": T("nothing_queued"), "live": busy}

    def api_queue():
        """! @brief POST /api/datasets/queue: queue one target."""
        t = str((request.get_json(silent=True) or {}).get("target") or "").strip()
        return jsonify(queue([t]) if t else {"success": False, "error": T("enter_link")})

    host.add_route("/api/datasets/queue", api_queue, methods=["POST"], endpoint="datasets_queue",
                   feature="fetch", level="write")
    host.add_panel("datasets_panel", "Datasets", place="settings:datasets", feature="fetch", blocks=[
        ui.status(intro, id="intro"),
        ui.form("links", [ui.field("links", T("from_link"), "textarea", help=T("links_help"),
                                   placeholder="https://huggingface.co/datasets/owner/name split=train score=MOS")],
                actions=[ui.action("queue", T("queue"), run=from_links, variant="primary", on_done="clear")]),
        ui.status(zoos, id="zoos"),
        ui.text(T("queue"), id="queue_h", tone="ok"),
        ui.status(queued, id="queue", poll=5),
    ])
