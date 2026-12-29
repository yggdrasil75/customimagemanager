"""! @file
@brief Helpers for fetchers that import whole photo libraries (Immich, Google
Takeout, Apple / iCloud). The queue, worker, watches (periodic runs), ledger
and ingest are the fetch module's; this file only has what those importers
share on top:

  * Tree - one merged view over export folders and .zip archives (Takeout and
    Apple split an export over many zips and put a photo in one archive and
    its sidecar in another; paths inside the zips line up, so they merge);
  * is_media / is_video - what the upload pipeline accepts as photo/video;
  * packet() - the upload-metadata dict for one photo: tags for the tagging
    module (incl. favourite / archived / hidden flags and people's names in the
    `people` namespace), description,
    named face regions, albums, and capture date + GPS as XMP, the last two
    only where the file carries none of its own (a camera's EXIF wins);
  * layout_meta() - the {year}/{month}/{folder} keys the folder template uses.
"""

import os
import re
import shutil
import threading
import uuid
import zipfile
import time
import json as _json
import time as _time
from flask import jsonify, request

from modules import ui_kit as _ui

## @brief The tagging namespace people's names are imported into.
PEOPLE_NS = "people"

## @brief The app's media-type registry (host.media), bound by the first importer's register.
_MT = None


def _bind(media):
    global _MT
    _MT = media
_BAD = re.compile(r"[\\/:*?\"<>|\x00-\x1f]+")


def is_media(name):
    """! @brief Photos and videos the upload pipeline accepts (not sidecars, CSVs, HTML)."""
    mt = _MT
    if mt is None:
        return False
    return os.path.splitext(name)[1].lower() in (mt.JXL_INPUT_EXTS | mt.RAW_INPUT_EXTS | mt.HEIF_INPUT_EXTS |
                                                 mt.VIDEO_EXTS)


def is_video(name):
    return _MT is not None and os.path.splitext(name)[1].lower() in _MT.VIDEO_EXTS


def safe_name(name, fallback="imported"):
    n = _BAD.sub("_", str(name or "")).strip(" .")
    return n[:180] or fallback


def embedded_facts(path, xmp_svc):
    """! @brief (has capture date, has GPS) in the file's own EXIF (HEIC and raws too).
    @param xmp_svc  the metadata module's "xmp" service (None: nothing known)."""
    if not xmp_svc:
        return False, False
    try:
        facts = xmp_svc["capture"](path)
    except Exception:
        return False, False
    return "exif:DateTimeOriginal" in facts, "exif:GPSLatitude" in facts


def packet(path, *, taken=None, gps=None, description="", tags=(), albums=(), favorite=False,
           archived=False, hidden=False, faces=(), people=(), opts=None, xmp_svc=None):
    """! @brief Upload metadata for one imported file. `opts` carries the user's
    choices: favorite_tag / archived_tag / hidden_tag ('' = don't tag),
    source_tag, overwrite_dates. `xmp_svc` is the metadata module's "xmp" service,
    which formats the date / GPS (None: neither is set).
    The packet's `tags` are tag texts the upload hands to the tagging module (dropped
    while it is off): people's names go to the `people` namespace, the rest as the
    source wrote them (default namespace general)."""
    o = opts or {}
    out_tags = [t for t in tags if t]
    for flag, key, default in ((favorite, "favorite_tag", "favorite"), (archived, "archived_tag", "archived"),
                               (hidden, "hidden_tag", "hidden")):
        t = o.get(key, default)
        if flag and t:
            out_tags.append(t)
    out_tags += [f"{PEOPLE_NS}:{p}" for p in people if p]
    if o.get("source_tag"):
        out_tags.append(o["source_tag"])
    regions = [{"class_name": "face", "region_name": f["name"], "cx": f["cx"], "cy": f["cy"], "w": f["w"],
                "h": f["h"], "confirmed": True, "region_tags": [], "region_description": ""}
               for f in faces if f.get("name")]
    meta = {"tags": list(dict.fromkeys(out_tags)), "description": description or "", "regions": regions}
    if albums:
        meta["albums"] = list(dict.fromkeys(a for a in albums if a))
    has_date, has_gps = embedded_facts(path, xmp_svc)
    xmp = {}
    if xmp_svc and taken is not None and (not has_date or o.get("overwrite_dates")):
        xmp["exif:DateTimeOriginal"] = xmp_svc["date"](taken)
    if xmp_svc and gps and (not has_gps or o.get("overwrite_gps")):
        xmp.update(xmp_svc["gps"](*(list(gps) + [None, None])[:3]))
    if xmp:
        meta["xmp"] = xmp
    return meta


def layout_meta(taken, folder=""):
    """! @brief Keys for the job's folder template, e.g. 'immich/{year}'."""
    folder = "/".join(safe_name(p) for p in str(folder or "").replace("\\", "/").split("/") if p.strip())
    return {"year": f"{taken.year:04d}" if taken else "unknown-date",
            "month": f"{taken.month:02d}" if taken else "00", "folder": folder}


# -- merged view over folders and zips ---------------------------------------
class Entry:
    __slots__ = ("vpath", "size", "crc", "mtime", "_open")

    def __init__(self, vpath, size, crc, opener, mtime=0.0):
        self.vpath, self.size, self.crc, self._open, self.mtime = vpath, size, crc, opener, mtime

    @property
    def name(self):
        return self.vpath.rsplit("/", 1)[-1]

    @property
    def folder(self):
        return self.vpath.rsplit("/", 1)[0] if "/" in self.vpath else ""

    def open(self):
        return self._open()

    def read(self):
        with self._open() as f:
            return f.read()

    def extract(self, tmpdir):
        dst = os.path.join(tmpdir, uuid.uuid4().hex[:8] + "-" + safe_name(self.name))
        with self._open() as src, open(dst, "wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)
        return dst

    def content_key(self):
        """! @brief Same bytes -> same key without reading them: zip members carry a
        CRC32; loose files fall back to size + name (album copies keep it)."""
        if self.crc is not None:
            return f"c{self.crc:08x}:{self.size}"
        return f"s{self.size}:{self.name.lower()}"


class Tree:
    def __init__(self, paths):
        self.entries = {}
        self._zips = []
        for p in paths:
            if os.path.isdir(p):
                self._add_dir(p)
            elif zipfile.is_zipfile(p):
                self._add_zip(p)
            elif os.path.isfile(p):
                self._add_file(p, os.path.basename(p))
            else:
                raise FileNotFoundError(f"not a folder or zip archive: {p}")

    def _add_file(self, full, vpath):
        st = os.stat(full)
        self.entries[vpath] = Entry(vpath, st.st_size, None, lambda f=full: open(f, "rb"), st.st_mtime)

    def _add_dir(self, root):
        for dp, dns, fns in os.walk(root):
            dns[:] = [d for d in dns if not d.startswith(".")]
            for fn in fns:
                full = os.path.join(dp, fn)
                if fn.lower().endswith(".zip") and zipfile.is_zipfile(full):
                    self._add_zip(full)
                    continue
                self._add_file(full, os.path.relpath(full, root).replace(os.sep, "/"))

    def _add_zip(self, path):
        zf = zipfile.ZipFile(path)
        self._zips.append(zf)
        lock = threading.Lock()
        for info in zf.infolist():
            if info.is_dir():
                continue
            vpath = info.filename.replace("\\", "/").lstrip("/")
            def _op(zf=zf, info=info):
                with lock:                      # ZipFile objects aren't thread-safe
                    return zf.open(info)
            self.entries[vpath] = Entry(vpath, info.file_size, info.CRC, _op)

    def close(self):
        for z in self._zips:
            try: z.close()
            except Exception: pass

    def by_folder(self):
        out = {}
        for e in self.entries.values():
            out.setdefault(e.folder, []).append(e)
        return out


def export_sets(folder, settle_s=600):
    """! @brief Group an import folder's contents into export sets: Takeout parts
    'takeout-<stamp>-001.zip...' form one set; any other zip or sub-folder is its
    own set. Anything modified in the last `settle_s` seconds (still being
    copied or synced in) is left for a later run. -> [(set_id, [paths], signature)]"""
    now = time.time()
    groups = {}
    for n in sorted(os.listdir(folder)):
        if n.startswith("."):
            continue
        p = os.path.join(folder, n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if settle_s > 0 and now - st.st_mtime < settle_s:
            continue
        m = re.match(r"^(takeout-\d{8}T\d{6}Z)-\d+\.zip$", n, re.I) or \
            re.match(r"^(.+?) Part \d+ of \d+\.zip$", n, re.I)          # Apple: "iCloud Photos Part 1 of 7.zip"
        if m:
            sid = m.group(1)
        elif os.path.isdir(p) or n.lower().endswith(".zip"):
            sid = n
        else:
            continue
        groups.setdefault(sid, []).append((p, st))
    out = []
    for sid, members in groups.items():
        sig = ";".join(f"{os.path.basename(p)}:{st.st_size}:{int(st.st_mtime)}" for p, st in members)
        out.append((sid, [p for p, _ in members], sig))
    return out


# -- importer sources + the standard importer routes -------------------------
# A SOURCE is one thing an importer pulls from: an Immich account, a Takeout
# folder, an iCloud login. Its job target is "<fetcher>:<source id>", so
# "import now" is a fetch-queue row and "every N hours" is a fetch watch on
# that target - no importer has its own queue, worker or scheduler.

SOURCES_DDL = """
CREATE TABLE IF NOT EXISTS import_sources (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    fetcher  TEXT NOT NULL,
    label    TEXT DEFAULT '',
    config   TEXT NOT NULL DEFAULT '{}',     -- options shown in the UI
    secrets  TEXT NOT NULL DEFAULT '{}',     -- API keys etc.; sealed, never sent back to the browser
    status   TEXT DEFAULT '',                -- e.g. 'needs sign-in'
    created  REAL, updated REAL
);
"""


def import_root(host):
    return os.path.abspath(str(host.config.get("import_root") or "imports"))


def resolve_in_root(host, rel):
    """! @brief A path chosen in the UI, confined to the import folder."""
    root = import_root(host)
    p = os.path.abspath(os.path.join(root, str(rel or "")))
    if p != root and not p.startswith(root + os.sep):
        raise ValueError(f"{rel!r} is outside the import folder")
    if not os.path.exists(p):
        raise ValueError(f"{rel!r} does not exist in {root}")
    return p


def folder_template(tpl, default):
    """! @brief The fetch module reads a placeholder in a template's LAST segment as the
    file name (gallery-dl style: '{category}/{id}'). Importer templates are
    folders ('immich/{year}'), so the original name is appended unless the
    user already names the file."""
    tpl = str(tpl or default or "").strip().strip("/")
    last = tpl.rsplit("/", 1)[-1]
    if "{" in last and not any(k in last for k in ("{original_name}", "{filename}", "{ext}")):
        tpl += "/{original_name}"
    return tpl


class Importer:
    """! @brief The server half of one importer's settings tab. The module supplies:

      fetcher_id     the id it registers with the fetch registry
      validate(cfg, secrets, source_id) -> (cfg, secrets, label, prompt|None)
                     check/normalise a save; may raise ValueError; `prompt`
                     asks the UI for one more value (a 2FA code) and names
                     the action it goes to
      actions        {name: fn(source_row, body) -> dict} for such prompts
      default_folder the folder template, e.g. 'immich/{year}'
      file_source    True for importers that read the import folder
      default_path   the folder in the import folder that is read when none is chosen
                     (made when it isn't there); "" when one has to be chosen
    """

    def __init__(self, host, fetcher_id, *, validate, actions=None, default_folder="", file_source=False,
                 state_extra=None, default_path=""):
        self.host, self.fid, self.validate = host, fetcher_id, validate
        self.actions, self.default_folder = actions or {}, default_folder
        self.file_source, self.state_extra, self.default_path = file_source, state_extra, default_path
        self._json, self._time, self._jsonify, self._request = _json, _time, jsonify, request
        host.add_table(SOURCES_DDL, kind="state")  # import accounts and their secrets
        host.on_startup(self._seal_old)
        _register_shared(host)
        base, ep = f"/api/import/{fetcher_id}", f"import_{fetcher_id}"
        for rule, fn, methods, level in (("/state", self.api_state, ["GET"], "read"),
                                         ("/view", self.api_view, ["GET"], "read"),
                                         ("/save_form", self.api_save_form, ["POST"], "write"),
                                         ("/failures_view", self.api_failures_view, ["POST"], "read"),
                                         ("/save", self.api_save, ["POST"], "write"),
                                         ("/run", self.api_run, ["POST"], "write"),
                                         ("/delete", self.api_delete, ["POST"], "write"),
                                         ("/action", self.api_action, ["POST"], "write"),
                                         ("/failures", self.api_failures, ["GET"], "read")):
            host.add_route(base + rule, fn, methods=methods, endpoint=ep + rule.replace("/", "_"),
                           feature="import", level=level)
        if file_source:
            host.add_route(base + "/browse", self.api_browse, endpoint=ep + "_browse", feature="import")

    ## @brief helpers used by the fetcher
    def target(self, source_id):
        return f"{self.fid}:{int(source_id)}"

    def source(self, target_or_id):
        sid = str(target_or_id).split(":", 1)[-1]
        r = self.host.db().execute("SELECT * FROM import_sources WHERE id=? AND fetcher=?",
                                   (int(sid), self.fid)).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["config"] = self._json.loads(d["config"] or "{}")
        d["secrets"] = self._open(d["secrets"])
        return d

    def _open(self, text):
        """! @brief The {key: secret} of a row's sealed column ({} when it can't be read)."""
        try:
            got = self.host.core.unseal(text or "{}")
        except self.host.core.SealError as e:
            self.host.logger.error(f"import {self.fid}: saved secrets can't be read, enter them again: {e}")
            return {}
        return self._json.loads(got) if isinstance(got, str) else got     # str: saved before sealing

    def _seal_old(self):
        """! @brief Once, at startup: seal the secrets an earlier version stored as they were."""
        for r in self.host.db().execute("SELECT id, secrets FROM import_sources WHERE fetcher=? "
                                        "AND secrets NOT IN ('', '{}')", (self.fid,)).fetchall():
            if not self.host.core.is_sealed(r["secrets"]):
                self.update_source(r["id"], secrets=self._open(r["secrets"]))

    def update_source(self, sid, **cols):
        if not isinstance(cols.get("config", ""), str):
            cols["config"] = self._json.dumps(cols["config"])
        if "secrets" in cols:
            cols["secrets"] = self._sealed(cols["secrets"])
        cols["updated"] = self._time.time()
        sets = ", ".join(f"{k}=?" for k in cols)
        def _do():
            db = self.host.db(); db.execute(f"UPDATE import_sources SET {sets} WHERE id=?", list(cols.values()) + [sid]); db.commit()
        self.host.core.db_retry(_do)

    def _sealed(self, secrets):
        """! @brief {key: secret} as the column stores it (JSON as it is without cryptography)."""
        out = self.host.core.seal(secrets) if secrets else "{}"
        return out if isinstance(out, str) else self._json.dumps(out)

    def _fetch(self):
        return self.host.get_service("fetch")

    def _public(self, r):
        d = dict(r)
        d["config"] = self._json.loads(d["config"] or "{}")
        d["has_secrets"] = bool(self._open(d.pop("secrets")))
        return d

    ## @brief routes
    def api_state(self):
        f = self._fetch()
        try:
            f.reconcile()
        except Exception as e:
            self.host.logger.warning(f"import {self.fid}: reconcile: {e}")
        rows = self.host.db().execute("SELECT * FROM import_sources WHERE fetcher=? ORDER BY id",
                                      (self.fid,)).fetchall()
        watches = {w["target"]: w for w in f.watches(self.fid)}
        jobs = f.jobs(self.fid, 60)
        out = []
        for r in rows:
            d = self._public(r)
            t = self.target(r["id"])
            d["target"] = t
            d["watch"] = watches.get(t)
            d["jobs"] = [j for j in jobs if j["target"] == t][:5]
            d["ledger"] = {x["status"]: x["n"] for x in self.host.db().execute(
                "SELECT status, COUNT(*) n FROM fetch_items WHERE fetcher=? AND scope LIKE ? GROUP BY status",
                (self.fid, f"{r['id']}:%"))}
            out.append(d)
        body = {"ok": True, "sources": out, "import_root": import_root(self.host) if self.file_source else None}
        if self.state_extra:
            body.update(self.state_extra())
        return self._jsonify(body)

    def api_save(self):
        out, code = self._save(self._request.get_json(silent=True) or {})
        return self._jsonify(out), code

    def _save(self, d):
        """! @brief Save a source ({id, config, secrets, run_now}). @return (reply, status)."""
        sid = int(d.get("id") or 0)
        prev = self.source(sid) if sid else None
        cfg = {k: v for k, v in (d.get("config") or {}).items()}
        if self.default_path and cfg.get("path") in (None, "", self.default_path):
            cfg["path"] = self.default_path
            os.makedirs(os.path.join(import_root(self.host), self.default_path), exist_ok=True)
        secrets = dict(prev["secrets"]) if prev else {}
        for k, v in (d.get("secrets") or {}).items():
            if v not in (None, ""):
                secrets[k] = v                     # blank = keep the stored one
        try:
            cfg, secrets, label, prompt = self.validate(cfg, secrets, sid or None)
        except ValueError as e:
            return {"ok": False, "error": str(e)}, 400
        now = self._time.time()
        if sid:
            self.update_source(sid, label=label, config=cfg, secrets=secrets, status="needs sign-in" if prompt else "")
        else:
            def _ins():
                db = self.host.db()
                cur = db.execute("INSERT INTO import_sources(fetcher, label, config, secrets, status, created, updated) "
                                 "VALUES (?,?,?,?,?,?,?)", (self.fid, label, self._json.dumps(cfg),
                                                            self._sealed(secrets),
                                                            "needs sign-in" if prompt else "", now, now))
                db.commit()
                return cur.lastrowid
            sid = self.host.core.db_retry(_ins)
        folder = folder_template(cfg.get("folder"), self.default_folder)
        every = float(cfg.get("every_h") or 0)
        self._fetch().watch(self.target(sid), folder, every if every > 0 else None, self.fid,
                            enabled=not prompt, queued_now=bool(d.get("run_now")))
        if d.get("run_now") and not prompt:
            self._fetch().enqueue(self.target(sid), folder, self.fid)
        return {"ok": True, "id": sid, "prompt": self._prompt(sid, prompt)}, 200

    def api_run(self):
        d = self._request.get_json(silent=True) or {}
        src = self.source(d.get("id"))
        if src is None:
            return self._jsonify({"ok": False, "error": self.host.core.t("fetch.msg.no_such_source")}), 404
        if src["status"]:
            return self._jsonify({"ok": False, "error": f"{src['label']}: {src['status']}"}), 409
        if d.get("retry_failed"):
            def _do():
                db = self.host.db()
                db.execute("UPDATE fetch_items SET attempts=0 WHERE fetcher=? AND scope LIKE ? AND status='failed'",
                           (self.fid, f"{src['id']}:%"))
                db.commit()
            self.host.core.db_retry(_do)
        self._fetch().enqueue(self.target(src["id"]), folder_template(src["config"].get("folder"), self.default_folder),
                              self.fid)
        return self._jsonify({"ok": True})

    def api_delete(self):
        d = self._request.get_json(silent=True) or {}
        src = self.source(d.get("id"))
        if src is None:
            return self._jsonify({"ok": False, "error": self.host.core.t("fetch.msg.no_such_source")}), 404
        self._fetch().watch(self.target(src["id"]), "", None, self.fid)
        def _do():
            db = self.host.db(); db.execute("DELETE FROM import_sources WHERE id=?", (src["id"],)); db.commit()
        self.host.core.db_retry(_do)
        return self._jsonify({"ok": True})

    def api_action(self):
        d = self._request.get_json(silent=True) or {}
        src = self.source(d.get("id"))
        fn = self.actions.get(str(d.get("action") or ""))
        if src is None or fn is None:
            return self._jsonify({"ok": False, "error": self.host.core.t("fetch.msg.unknown_action")}), 404
        try:
            res = fn(src, d) or {}
        except ValueError as e:
            return self._jsonify({"ok": False, "error": str(e)}), 400
        if res.get("signed_in"):
            self.update_source(src["id"], status="")
            self._fetch().watch(self.target(src["id"]), folder_template(src["config"].get("folder"), self.default_folder),
                                float(src["config"].get("every_h") or 0) or None, self.fid, enabled=True)
        if res.get("prompt"):
            res = dict(res, prompt=self._prompt(src["id"], res["prompt"]))
        return self._jsonify({"ok": True, **res})

    def _prompt(self, sid, prompt):
        """! @brief A validator's prompt ({message, label, button, action, field}) with where
        its answer goes, so any front end can ask it (modules/ui_kit.py: prompt)."""
        if not prompt:
            return prompt
        return dict(prompt, url=f"/api/import/{self.fid}/action",
                    body={"id": sid, "action": prompt.get("action")})

    # -- the declared Settings tab (fetch's panels.add_import_tab) --------------------------
    def _spec(self):
        """! @brief This importer's declared Settings tab spec."""
        return (self._fetch().import_specs or {}).get(self.fid) or {"fields": [], "common": True}

    def api_view(self):
        """! @brief The tab's status view: one item per source with its state and actions."""
        t = self.host.core.t
        T = lambda key, default, **p: t("fetch.ui.imp." + key, default, **p)
        f = self._fetch()
        try:
            f.reconcile()
        except Exception as e:
            self.host.logger.warning(f"import {self.fid}: reconcile: {e}")
        base, form = f"/api/import/{self.fid}", "source"
        watches = {w["target"]: w for w in f.watches(self.fid)}
        jobs = f.jobs(self.fid, 60)
        items, live = [], False
        for r in self.host.db().execute("SELECT * FROM import_sources WHERE fetcher=? ORDER BY id",
                                        (self.fid,)).fetchall():
            src = self._public(r)
            tgt = self.target(r["id"])
            w = watches.get(tgt)
            j = next((x for x in jobs if x["target"] == tgt), None)
            led = {x["status"]: x["n"] for x in self.host.db().execute(
                "SELECT status, COUNT(*) n FROM fetch_items WHERE fetcher=? AND scope LIKE ? GROUP BY status",
                (self.fid, f"{r['id']}:%"))}
            active = bool(j and j["status"] in ("pending", "downloading"))
            live = live or active
            lines = [T("imported", "imported {n}", n=led.get("done", 0))
                     + (", " + T("ingesting", "{n} ingesting", n=led["queued"]) if led.get("queued") else "")]
            if led.get("failed"):
                lines.append({"text": T("failed_n", "{n} failed", n=led["failed"]), "tone": "danger"})
            if j:
                st = {"pending": "queued", "downloading": "running"}.get(j["status"], j["status"])
                when = self._time.strftime("%Y-%m-%d %H:%M", self._time.localtime(j["updated"])) if j["updated"] else ""
                lines.append("{} {} | {}{}".format(T("st." + st, st), when,
                                                   T("handed", "handed over {n}", n=j["downloaded"] + (
                                                       " / {}".format(j["total"]) if j["total"] else "")),
                                                   " | " + j["message"] if j.get("message") else ""))
                if j.get("error"):
                    lines.append({"text": j["error"], "tone": "danger"})
            else:
                lines.append(T("never_run", "never run"))
            fill = dict(src["config"], id=r["id"])
            acts = []
            if r["status"]:
                acts.append(_ui.row_action(T("sign_in_again", "Sign in again"), fill=form, values=fill))
            elif active:
                acts.append(_ui.row_action(t("common.stop", "Stop"), url="/api/fetch/cancel", body={"id": j["id"]}))
            else:
                acts.append(_ui.row_action(T("import_now", "Import now"), url=base + "/run", body={"id": r["id"]},
                                           variant="ok"))
            if led.get("failed"):
                acts.append(_ui.row_action(T("retry_failed", "Retry failed"), url=base + "/run",
                                           body={"id": r["id"], "retry_failed": True}))
                acts.append(_ui.row_action(T("failures", "Failures"), url=base + "/failures_view",
                                           body={"id": r["id"]}))
            acts.append(_ui.row_action(t("common.edit", "Edit"), fill=form, values=fill))
            acts.append(_ui.row_action(t("common.remove", "Remove"), url=base + "/delete", body={"id": r["id"]},
                                       confirm=T("remove_confirm", "Remove {name}?", name=src["label"]),
                                       variant="danger"))
            items.append({"title": src["label"] or tgt, "tone": "danger" if r["status"] else None,
                          "badge": r["status"] or (T("every_n_h", "every {n}h", n=w["every_h"])
                                                   if w and w["enabled"] else T("manual", "manual")),
                          "badge_tone": "danger" if r["status"] else None, "lines": lines,
                          "progress": {"done": j["downloaded"], "total": j["total"]}
                          if active and j["total"] else None, "actions": acts})
        view = {"items": items, "empty": T("none_yet", "None yet."), "live": live}
        if self.file_source:
            root = import_root(self.host)
            entries = []
            if os.path.isdir(root):
                for n in sorted(os.listdir(root)):
                    if not n.startswith(".") and (os.path.isdir(os.path.join(root, n)) or n.lower().endswith(".zip")):
                        entries.append([n, n + ("" if os.path.isdir(os.path.join(root, n)) else " (zip)")])
            if self.default_path:
                first = [self.default_path, T("default_path", "{path} (default)", path=self.default_path)]
                entries = [e for e in entries if e[0] != self.default_path]
            else:
                first = ["", T("choose", "choose...") if os.path.isdir(root)
                         else T("folder_missing", "{root} does not exist", root=root)]
            view["options"] = {"paths": [first] + entries}
        if self.state_extra:
            extra = self.state_extra() or {}
            if extra.get("note"):
                view["note"] = str(extra["note"])
        return self._jsonify(view)

    def api_save_form(self):
        """! @brief The tab's form saved: secrets (password fields) apart from the config;
        ?run=1 imports right away. Answers like /save (a prompt asks for a 2FA code)."""
        d = self._request.get_json(silent=True) or {}
        spec = self._spec()
        secret = {f["key"] for f in spec["fields"] if f.get("secret")}
        cfg = {k: v for k, v in d.items() if k not in secret and k not in ("id", "filename")}
        secrets = {k: v for k, v in d.items() if k in secret}
        body = {"id": int(d.get("id") or 0), "config": cfg, "secrets": secrets,
                "run_now": self._request.args.get("run") == "1"}
        data, code = self._save(body)
        if data.get("ok") and not data.get("prompt"):
            t = self.host.core.t
            data["message"] = t("fetch.ui.imp." + ("started" if body["run_now"] else "saved"),
                                "Saved.", title=self.fid)
        return self._jsonify(data), code

    def api_failures_view(self):
        """! @brief A source's failed items as a view (shown in a popup)."""
        sid = int((self._request.get_json(silent=True) or {}).get("id") or 0)
        rows = self.host.db().execute("SELECT name, item_key, error, attempts FROM fetch_items "
                                      "WHERE fetcher=? AND scope LIKE ? AND status='failed' "
                                      "ORDER BY updated DESC LIMIT 300", (self.fid, f"{sid}:%")).fetchall()
        return self._jsonify({"ok": True, "view": {"table": {
            "head": ["item", "tries", "error"],
            "rows": [[r["name"] or r["item_key"], r["attempts"], r["error"]] for r in rows]}}})

    def api_failures(self):
        sid = int(self._request.args.get("id") or 0)
        rows = self.host.db().execute("SELECT name, item_key, error, attempts, updated FROM fetch_items "
                                      "WHERE fetcher=? AND scope LIKE ? AND status='failed' "
                                      "ORDER BY updated DESC LIMIT 300", (self.fid, f"{sid}:%")).fetchall()
        return self._jsonify({"ok": True, "rows": [dict(r) for r in rows]})

    def api_browse(self):
        root = import_root(self.host)
        out = []
        if os.path.isdir(root):
            for n in sorted(os.listdir(root)):
                if n.startswith("."):
                    continue
                p = os.path.join(root, n)
                if os.path.isdir(p):
                    out.append({"name": n, "kind": "folder"})
                elif n.lower().endswith(".zip"):
                    out.append({"name": n, "kind": "zip", "size": os.path.getsize(p)})
        return self._jsonify({"ok": True, "root": root, "exists": os.path.isdir(root), "entries": out})


_shared_done = set()


def _register_shared(host):
    """! @brief Registered once however many importers are enabled."""
    _bind(host.media)
    if id(host) in _shared_done:
        return
    _shared_done.add(id(host))
    host.register_feature("import", "Import libraries from other photo services",
                          section="import", section_label="Import", default="block",
                          role_defaults={"viewer": "block", "uploader": "block", "custom": "block"})
    host.add_config_key("import_root", default="imports",
                        validate=lambda v: str(v or "imports").strip() or "imports")
    host.add_settings_field(key="import_root", label="Import folder", kind="text",
                            pane="general", tab="general", section="system",
                            help="For Takeout and Apple export zips.")


# -- items and the one delivery loop every importer uses --------------------
class Item:
    """! @brief One photo/video an importer found.

    key       the source's stable id (asset id, content key) - the ledger key
    opener    fn(tmpdir) -> local path of the file (download / extract)
    taken     aware capture datetime or None; gps (lat, lon[, alt]) or None
    faces     [{"name", "cx", "cy", "w", "h"}]; people: names without boxes
    companions  items delivered right after this one that inherit its date,
              albums, flags (the video half of a live photo)
    skip      reason: recorded in the ledger, nothing fetched (re-decided each run)
    folder    the source's own folder, for the {folder} template key
    """

    __slots__ = ("key", "name", "opener", "size", "taken", "gps", "description", "tags", "albums",
                 "favorite", "archived", "hidden", "faces", "people", "companions", "skip", "folder", "extra")

    def __init__(self, key, name, opener, *, size=None, taken=None, gps=None, description="", tags=(),
                 albums=(), favorite=False, archived=False, hidden=False, faces=(), people=(), companions=(),
                 skip="", folder="", extra=None):
        self.key, self.name, self.opener, self.size = str(key), name, opener, size
        self.taken, self.gps, self.description = taken, gps, description or ""
        self.tags, self.albums = list(tags), list(dict.fromkeys(a for a in albums if a))
        self.favorite, self.archived, self.hidden = bool(favorite), bool(archived), bool(hidden)
        self.faces, self.people, self.companions = list(faces), list(people), list(companions)
        self.skip, self.folder, self.extra = skip or "", folder or "", extra


def _inherit(comp, parent):
    comp.taken = comp.taken or parent.taken
    comp.gps = comp.gps or parent.gps
    comp.albums = list(dict.fromkeys(parent.albums + comp.albums))
    comp.tags = list(dict.fromkeys(parent.tags + comp.tags))
    comp.description = comp.description or parent.description
    comp.favorite, comp.archived = comp.favorite or parent.favorite, comp.archived or parent.archived
    comp.hidden = comp.hidden or parent.hidden
    comp.folder = comp.folder or parent.folder
    comp.people = comp.people or parent.people
    if parent.skip and not comp.skip:
        comp.skip = parent.skip


def deliver(ctx, items, tmpdir, on_file, opts):
    """! @brief Hand Items to the fetch module's ingest: skip what the ledger already
    has, record skips and failures, fetch each file through its opener, attach
    its metadata packet, and let companions follow their still. Yields
    (path, meta) per file so the fetch worker can pace itself, wait for disk
    space and honour Stop."""
    for it in items:
        if ctx.stopping():
            return
        yield from _deliver_one(ctx, it, tmpdir, on_file, opts)
        for comp in it.companions:
            _inherit(comp, it)
            yield from _deliver_one(ctx, comp, tmpdir, on_file, opts)


def _deliver_one(ctx, it, tmpdir, on_file, opts):
    if ctx.seen(it.key):
        return
    if it.skip:
        ctx.skip(it.key, it.skip, it.name)
        return
    try:
        path = it.opener(tmpdir)
        meta = {"filename": safe_name(it.name), "_move": True, **layout_meta(it.taken, it.folder),
                "packet": packet(path, taken=it.taken, gps=it.gps, description=it.description, tags=it.tags,
                                 albums=it.albums, favorite=it.favorite, archived=it.archived, hidden=it.hidden,
                                 faces=it.faces, people=it.people, opts=opts,
                                 xmp_svc=ctx.service("xmp"))}
    except Exception as e:
        ctx.fail(it.key, f"{type(e).__name__}: {e}", it.name)
        return
    on_file(path, meta, key=it.key)
    if os.path.exists(path):
        try: os.remove(path)
        except OSError: pass
    yield path, meta


def map_meta(meta):
    """! @brief fetch map_meta for importers: the prepared upload metadata packet."""
    return dict((meta or {}).get("packet") or {})


def run_export_folder(ctx, imp, src, tmpdir, on_file, items_of):
    """! @brief Shared by the Takeout and Apple-export importers: the source is a zip
    or a folder in the import folder. A folder is split into export sets
    (all parts of one Takeout, one Apple export, or any other zip / sub-
    folder); a set already delivered whole is skipped until it changes, so a
    watched folder only reads what's new. items_of(tree) -> Items."""
    cfg = src["config"]
    base = resolve_in_root(imp.host, cfg.get("path"))
    if os.path.isdir(base):
        # a file still being copied / synced in is left for a later run
        sets = export_sets(base, settle_s=float(cfg.get("settle_min", 10)) * 60)
    else:
        st = os.stat(base)
        sets = [(os.path.basename(base), [base], f"{st.st_size}:{int(st.st_mtime)}")]
    if not sets:
        ctx.message("nothing (settled) to import yet in " + base)
        return
    retrying = imp.host.db().execute("SELECT 1 FROM fetch_items WHERE fetcher=? AND scope=? AND status='failed' "
                                     "AND attempts<3 LIMIT 1", (ctx.fetcher, ctx.scope)).fetchone() is not None
    for sid, paths, sig in sets:
        marker = f"set:{sid}:{sig}"
        if ctx.seen(marker) and not retrying:
            continue
        tree = Tree(paths)
        try:
            ctx.message(f"reading {sid}...")
            items = list(items_of(tree))
            ctx.total((ctx._total or 0) + len(items))
            ctx.message("")
            before = ctx._counts["failed"]
            yield from deliver(ctx, items, tmpdir, on_file, cfg)
            if ctx.stopping():
                return
            if ctx._counts["failed"] == before:
                ctx.mark(marker, "done", name=sid)
        finally:
            tree.close()
