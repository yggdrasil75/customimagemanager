"""! @file
@brief Upscale jobs: one at a time on a worker thread, with progress and cancel.

A job reads the stored picture as displayed (EXIF orientation applied), runs
the `upscale` capability (several passes when the factor asked for is above
the model's own, then a Lanczos resize to the exact size) and writes it back:

  copy     a new file next to the original, "<name>_x<factor>", through the
           upload queue: converted to the library's storage format, indexed,
           with the original's tags, description, regions and albums, its EXIF
           (date, GPS, camera; Orientation reset to 1) and ICC profile.
  replace  the original's bytes swapped in place (core move_file with content),
           same format, EXIF / IPTC / XMP / ICC kept, the original copied to
           <media>/.cim/upscale_originals/ first unless that is turned off.

Either way the result carries Xmp.cim.Data["upscale"] = {source, model, factor}.
"""
import contextlib
import math
import os
import shutil
import threading
import time
import uuid

from PIL import Image

from . import upscaler

REPLACE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".jxl"}
_PIL_FORMAT = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
               ".tif": "TIFF", ".tiff": "TIFF", ".bmp": "BMP"}


class Canceled(Exception):
    """! @brief The job was canceled while it ran."""


def factor_label(f):
    """! @brief 4.0 -> "4", 2.5 -> "2.5"."""
    return ("%g" % round(float(f), 3))


def plan_passes(native, target):
    """! @brief How many model passes reach `target` with a model of factor `native`."""
    if native <= 1.0001 or target <= native + 1e-6:
        return 1
    return int(math.ceil(math.log(target) / math.log(native) - 1e-9))


class Jobs:
    """! @brief The queue of upscale jobs and the thread that runs them."""

    def __init__(self, host, cfg):
        self.host = host
        self.cfg = cfg
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.jobs = {}          # id -> job dict
        self.order = []         # ids, oldest first
        self.thread = None

    # -- queue ------------------------------------------------------------
    def submit(self, rel, factor, mode, user):
        job = {"id": uuid.uuid4().hex[:12], "rel": rel, "factor": factor, "mode": mode,
               "user": user or "", "status": "queued", "progress": 0.0, "message": "",
               "error": "", "result": "", "created": time.time(), "started": None,
               "finished": None, "cancel": False}
        with self.cond:
            self.jobs[job["id"]] = job
            self.order.append(job["id"])
            self._trim()
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._loop, name="upscale", daemon=True)
                self.thread.start()
            self.cond.notify_all()
        return dict(job)

    def _trim(self):
        done = [i for i in self.order if self.jobs[i]["status"] in ("done", "error", "canceled")]
        for i in done[:-50]:
            self.order.remove(i)
            self.jobs.pop(i, None)

    def get(self, job_id):
        with self.lock:
            j = self.jobs.get(job_id)
            return dict(j) if j else None

    def list(self, user=None):
        with self.lock:
            return [dict(self.jobs[i]) for i in reversed(self.order)
                    if user is None or self.jobs[i]["user"] == user]

    def cancel(self, job_id):
        with self.lock:
            j = self.jobs.get(job_id)
            if not j or j["status"] in ("done", "error", "canceled"):
                return False
            j["cancel"] = True
            if j["status"] == "queued":
                j["status"], j["finished"] = "canceled", time.time()
            return True

    def _set(self, job, **kw):
        with self.lock:
            job.update(kw)

    def _loop(self):
        while True:
            with self.cond:
                job = next((self.jobs[i] for i in self.order if self.jobs[i]["status"] == "queued"), None)
                if job is None:
                    self.cond.wait(timeout=60)
                    continue
                job.update(status="running", started=time.time())
            try:
                result = self.run(job)
                self._set(job, status="done", result=result, progress=1.0, message="", finished=time.time())
            except Canceled:
                self._set(job, status="canceled", finished=time.time())
            except Exception as e:
                self.host.logger.error(f"upscale {job['rel']} failed: {e}", exc_info=True)
                self._set(job, status="error", error=str(e), finished=time.time())

    # -- one job ----------------------------------------------------------
    def run(self, job):
        host, core, cfg = self.host, self.host.core, self.cfg()
        rel = job["rel"]
        fp = host.safe_path(host.media_dir, rel)
        if not fp or not os.path.isfile(fp):
            raise RuntimeError("file not found")
        self._set(job, message="reading")
        img = core.read_image(fp)
        if img is None:
            raise RuntimeError("could not decode the picture")
        if img.dtype != "uint8":
            img = (img / (img.max() or 1) * 255).clip(0, 255).astype("uint8")
        h, w = img.shape[:2]

        self._set(job, message="loading model")
        run = host.request_model("upscale")
        model = getattr(run, "model", None)
        native = float(getattr(model, "scale", 0) or 0)
        if native <= 0:
            raise RuntimeError("the picked upscale model does not report its factor")
        factor = float(job["factor"] or native)
        out_w, out_h = int(round(w * factor)), int(round(h * factor))
        limit = float(cfg["upscale_max_mp"]) * 1e6
        if out_w * out_h > limit:
            raise RuntimeError("the result would be %.0f MP, over the %.0f MP limit (Settings -> Upscale)"
                               % (out_w * out_h / 1e6, limit / 1e6))
        passes = plan_passes(native, factor)
        tile = int(cfg["upscale_tile"])
        name = os.path.basename(getattr(model, "model_path", "") or "") or getattr(run.provider, "label", "")

        cur = img
        for n in range(passes):
            def progress(done, total, n=n):
                if job["cancel"]:
                    raise Canceled()
                self._set(job, progress=0.95 * (n + done / max(total, 1)) / passes)
            self._set(job, message="upscaling" + (" (pass %d of %d)" % (n + 1, passes) if passes > 1 else ""))
            cur = run(cur, tile=tile, progress=progress)
        cur = upscaler.resize_to(cur, out_w, out_h)
        if job["cancel"]:
            raise Canceled()

        info = {"source": rel, "model": name, "factor": factor_label(factor),
                "from": [w, h], "to": [out_w, out_h], "at": int(time.time())}
        self._set(job, message="saving", progress=0.96)
        if job["mode"] == "replace":
            return self._replace(job, fp, rel, cur, info)
        return self._copy(job, fp, rel, cur, info)

    # -- writing ----------------------------------------------------------
    def _tmp_dir(self):
        d = os.path.join(self.host.media_dir, ".cim", "upscale_tmp")
        os.makedirs(d, exist_ok=True)
        return d

    def unique_stem(self, folder, stem):
        """! @brief stem, or stem_2, stem_3... so no file of any extension shares it."""
        base = os.path.join(self.host.media_dir, folder) if folder else self.host.media_dir
        taken = set()
        with contextlib.suppress(OSError):
            taken = {os.path.splitext(n)[0].lower() for n in os.listdir(base)}
        cand, n = stem, 2
        while cand.lower() in taken:
            cand, n = "%s_%d" % (stem, n), n + 1
        return cand

    def _copy_embedded(self, src, dst, w, h):
        """! @brief Every embedded metadata block of src into dst (the metadata service);
        set right for the new pixels."""
        md = self.host.get_service("metadata")
        if md is not None and getattr(md, "copy_embedded", None):
            md.copy_embedded(src, dst, w, h)

    def _encode(self, rel, fp, pixels, target):
        """! @brief The pixels as a file in `target`'s format (the encoding module: the
        library's format and quality), with the source's embedded metadata.
        @return (temp path, temp png to remove)."""
        host, enc = self.host, self.host.get_service("encoding")
        if not enc:
            raise RuntimeError("the encoding module is off: the result can't be stored")
        tmp = self._tmp_dir()
        out = os.path.join(tmp, uuid.uuid4().hex + target)
        png = os.path.join(tmp, uuid.uuid4().hex + ".png")
        Image.fromarray(pixels).save(png, "PNG", compress_level=1)
        if target == ".jxl":
            err = enc.encode_jxl(png, out, False, int(host.config.get("cjxl_threads") or 1))
        elif target == ".png":
            shutil.copy2(png, out)
            err = ""
        else:
            err = enc.convert_image(png, out)
        if err:
            raise RuntimeError(err)
        self._copy_embedded(fp, out, pixels.shape[1], pixels.shape[0])
        return out, png

    def _target_ext(self, rel, fp):
        """! @brief The extension a stored result gets: Settings -> Media's image format
        (a JPEG source stays JPEG when that is what the library keeps)."""
        enc = self.host.get_service("encoding")
        ext = os.path.splitext(rel)[1].lower()
        target = (enc.target_ext(rel, fp) if enc else None) or ext
        if target in (".jpg", ".jpeg") and ext in (".jpg", ".jpeg"):
            target = ext
        return target

    def _copy(self, job, fp, rel, pixels, info):
        """! @brief Store the upscaled pixels as a new file beside the source: a copy of the
        source with all its metadata (every embedded block and the sidecar, whatever they
        hold: description, keywords, boxes, albums, a module's data), through core
        copy_file. @return the new file's rel path."""
        host, core = self.host, self.host.core
        folder = os.path.dirname(rel)
        stem = self.unique_stem(folder, "%s_x%s" % (os.path.splitext(os.path.basename(rel))[0],
                                                     factor_label(info["factor"]).replace(".", "_")))
        target = self._target_ext(rel, fp)
        new_rel = "/".join(p for p in (folder, stem + target) if p)
        out, png = self._encode(rel, fp, pixels, target)
        try:
            for reason in host.emit("upload.check", folder=folder, filename=stem + target,
                                    size=os.path.getsize(out)):
                if reason:                      # the folder owner's quota
                    raise RuntimeError(str(reason))
            self._set(job, message="storing", progress=0.98)
            ok, err = core.copy_file(rel, new_rel, content=out)
            if not ok:
                raise RuntimeError(err or "storing the copy failed")
        finally:
            for p in (out, png):
                with contextlib.suppress(OSError):
                    os.remove(p)
        self._upright(new_rel)
        with contextlib.suppress(Exception):
            core.set_file_data(new_rel, "upscale", info)
        host.core.audit("upscale", f"file={rel!r} -> {new_rel!r} factor={info['factor']} model={info['model']!r}")
        return new_rel

    def _upright(self, rel):
        """! @brief A JXL keeps its orientation in the sidecar: the pixels are already upright."""
        with contextlib.suppress(Exception):
            fp = self.host.safe_path(self.host.media_dir, rel)
            if (self.host.core.image_adjust(fp) or {}).get("orientation") not in (None, 1):
                self.host.update_file(rel, exif={"Orientation": 1})

    def _replace(self, job, fp, rel, pixels, info):
        """! @brief The upscaled pixels replace the original, stored like any picture: in
        Settings -> Media's image format and quality (encoding module), so a JPEG becomes
        the library's format (JXL by default) under the same name stem."""
        host, core, cfg = self.host, self.host.core, self.cfg()
        ext = os.path.splitext(rel)[1].lower()
        if ext not in REPLACE_EXTS:
            raise RuntimeError("replacing %s files is not supported; make a copy instead" % ext)
        target = self._target_ext(rel, fp)
        new_rel = os.path.splitext(rel)[0] + target
        out, png = None, None
        try:
            out, png = self._encode(rel, fp, pixels, target)
            if new_rel != rel and os.path.exists(host.safe_path(host.media_dir, new_rel) or ""):
                raise RuntimeError(f"{new_rel} already exists")
            if cfg["upscale_keep_originals"]:
                bak = os.path.join(host.media_dir, ".cim", "upscale_originals", rel)
                if os.path.exists(bak):
                    b, e = os.path.splitext(bak)
                    bak = "%s.%d%s" % (b, int(time.time()), e)
                os.makedirs(os.path.dirname(bak), exist_ok=True)
                shutil.copy2(fp, bak)
            ok, err = core.move_file(rel, new_rel, content=out)
            if not ok:
                raise RuntimeError(err or "replacing the file failed")
            rel, fp = new_rel, host.safe_path(host.media_dir, new_rel)
        finally:
            for p in (out, png):
                if p:
                    with contextlib.suppress(OSError):
                        os.remove(p)
        self._upright(rel)
        with contextlib.suppress(Exception):
            core.set_file_data(rel, "upscale", info)
        host.core.audit("upscale_replace", f"file={rel!r} factor={info['factor']} model={info['model']!r}")
        return rel