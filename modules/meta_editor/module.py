"""! @file
@brief meta_editor - edit where and when a photo was taken, turn it, and crop it.

Everything is written into the file (or its XMP sidecar) through host.update_file,
so it travels with the picture and survives a DB rebuild:

  * Location: the EXIF GPS tags (GPSLatitude / Ref, GPSLongitude / Ref); a file
    with an XMP sidecar (every JXL) also gets exif:GPSLatitude / GPSLongitude in
    the sidecar, which is what the map module reads first. A video keeps it in the
    sidecar only (over the position its camera recorded). One file or many; a clear
    removes the tags.
  * Dates: set DateTimeOriginal (+ OffsetTimeOriginal) on many files, or shift
    each file's own original date by a delta. The metadata module's
    `set_date` service does the write when it is there.
  * Rotate: lossless and metadata-only - the EXIF Orientation turns a quarter
    left / right or mirrors (regions on the picture turn with it). An MP4 / MOV
    video turns through its display matrix (video_rotate.py).
  * Crop: non-destructive, Camera Raw's crs:HasCrop / CropTop / CropLeft /
    CropBottom / CropRight / CropAngle (0..1 of the unrotated frame, Adobe
    semantics). Thumbnails, `/api/file/<rel>?crop=1` and the export module show
    the crop; the viewer zooms to it with a "show original" toggle.

More than 50 files run as a background job with progress in the header status.
"""

import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from flask import jsonify, request

import common

from modules import ui_kit as ui

from . import geo_rw, video_rotate

MANIFEST = {
    "id":          "meta_editor",
    "name":        "Metadata editor: location, dates, rotate, crop",
    "version":     "1.2.0",
    "description": "Edit GPS and dates (one file or many), rotate losslessly and crop non-"
                   "destructively.",
    "core":        False,
    "requires":    ["metadata"],
    "after":       ["map"],
    "pip":         [],
    "assets":      ["meta_editor.js", "meta_editor.css"],
}

FEATURE = "annot.meta"
## @brief Batches larger than this run as a background job.
BULK_INLINE_MAX = 50
_MAX_FILES = 20000

_DDL = """
CREATE TABLE IF NOT EXISTS meta_editor_versions (
    rel_path TEXT PRIMARY KEY,
    v        INTEGER NOT NULL DEFAULT 0
);
"""

## @brief Turn ops as the EXIF Orientation that applies them to the displayed frame.
_TURNS = {"right": 6, "cw": 6, "left": 8, "ccw": 8, "flip": 2, "mirror": 2, "flip_v": 4}

_DT = re.compile(r"^\s*(\d{4})[-:/](\d{1,2})[-:/](\d{1,2})(?:[T\s]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?")
_OFFSET = re.compile(r"^([+-])(\d{2}):?(\d{2})$")


def parse_datetime(value):
    """! @brief "YYYY-MM-DD[ HH:MM[:SS]]" (also EXIF "YYYY:MM:DD ...", any tail
    ignored) -> naive datetime, or None."""
    m = _DT.match(str(value or ""))
    if not m:
        return None
    try:
        return datetime(*(int(g) if g else 0 for g in m.groups()))
    except ValueError:
        return None


def parse_offset(value):
    """! @brief A UTC offset ("+02:00", "-0530", "Z") as "+HH:MM"; "" when empty;
    None when malformed."""
    s = str(value or "").strip()
    if not s:
        return ""
    if s.upper() == "Z":
        return "+00:00"
    m = _OFFSET.match(s)
    if not m or int(m.group(2)) > 14 or int(m.group(3)) > 59:
        return None
    return f"{m.group(1)}{m.group(2)}:{m.group(3)}"


def _offset_delta(offset):
    """! @brief "+HH:MM" -> timedelta (zero for "")."""
    m = _OFFSET.match(offset or "")
    if not m:
        return timedelta(0)
    d = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
    return -d if m.group(1) == "-" else d


def _turn_path(d, op):
    """! @brief An SVG path of normalised coordinates (M/L/C/Z) turned by `op`."""
    toks = re.findall(r"[MLCZz]|-?\d*\.?\d+(?:[eE][-+]?\d+)?", d or "")
    out, nums = [], []
    for t in toks:
        if t in "MLCZz":
            out.append(t)
            continue
        nums.append(float(t))
        if len(nums) == 2:
            x, y = common.orient_point(op, nums[0], nums[1])
            out.append(f"{x:.5f} {y:.5f}")
            nums = []
    return " ".join(out)


def turn_pose(pose, op):
    """! @brief A pose dict ({people: [{keypoints}]} or one {keypoints} skeleton) turned by
    `op`; a mirror swaps left / right points (common.orient_keypoints)."""
    if not isinstance(pose, dict):
        return pose
    pose = dict(pose)
    if isinstance(pose.get("keypoints"), list):
        pose["keypoints"] = common.orient_keypoints(op, pose["keypoints"])
    if isinstance(pose.get("people"), list):
        pose["people"] = [turn_pose(p, op) for p in pose["people"]]
    return pose


def turn_region(b, op):
    """! @brief A region dict (cx, cy, w, h normalised; mask_svg paths, polygon, oriented
    box corners and its skeleton) turned by `op`."""
    b = dict(b)
    try:
        cx, cy, w, h = float(b["cx"]), float(b["cy"]), float(b["w"]), float(b["h"])
    except (KeyError, TypeError, ValueError):
        return b
    r = common.orient_rect(op, {"left": cx - w / 2, "top": cy - h / 2,
                                "right": cx + w / 2, "bottom": cy + h / 2})
    b.update(cx=(r["left"] + r["right"]) / 2, cy=(r["top"] + r["bottom"]) / 2,
             w=r["right"] - r["left"], h=r["bottom"] - r["top"])
    m = b.get("mask_svg")
    if isinstance(m, dict):
        b["mask_svg"] = {k: (_turn_path(v, op) if isinstance(v, str) else v) for k, v in m.items()}
    for k in ("polygon", "obb"):
        if isinstance(b.get(k), list):
            b[k] = common.orient_points(op, b[k])
    if b.get("pose"):
        b["pose"] = turn_pose(b["pose"], op)
    return b


def register(host):
    core = host.core
    geo_rw.bind(host)
    host.register_feature(FEATURE, "Location, dates, rotation, crop (write=edit)",
                          section="annotations", section_label="Image annotations",
                          default="write")
    host.add_table(_DDL, kind="cache")  # thumbnail version per file, for browser cache-busting

    jobs = {}
    jobs_lock = threading.Lock()

    # -- helpers -----------------------------------------------------------
    def _bad(msg, code=400):
        return jsonify({"success": False, "error": msg}), code

    def tr(key, **params):
        """! @brief This module's text `key` ("meta_editor.<key>" in locales/) in the request's language."""
        return core.t("meta_editor." + key, None, **params)

    def _items(data, kinds=("image",)):
        """! @brief [(rel, abs)] of the request's files of these media kinds, or (None, error
        response)."""
        names = data.get("filenames")
        if names is None and data.get("filename"):
            names = [data.get("filename")]
        if isinstance(names, str):
            names = [names]
        if (not isinstance(names, list) or not names or len(names) > _MAX_FILES
                or not all(isinstance(n, str) and n.strip() for n in names)):
            return None, _bad(tr("msg.filenames_required"))
        items, errors, missing = [], {}, 0
        for rel in dict.fromkeys(n.strip() for n in names):
            fp = host.safe_path(host.media_dir, rel)
            if not fp or not os.path.isfile(fp):
                errors[rel] = core.t("errors.file_not_found", None)
                missing += 1
            elif (host.media.input_kind(fp) or host.media.kind(fp)) not in kinds:
                errors[rel] = tr("msg.not_still" if kinds == ("image",) else "msg.not_picture")
            else:
                items.append((rel, fp))
        if not items:
            if len(errors) == 1 and missing:
                return None, _bad(core.t("errors.file_not_found", None), 404)
            return None, (jsonify({"success": False, "error": tr("msg.no_editable"),
                                   "errors": errors}), 400)
        return (items, errors), None

    def _bump(rel):
        """! @brief Forget the cached thumbnail / full JPEG and bump the tile version."""
        core.thumb_drop(rel)
        row = host.db().execute("SELECT v FROM meta_editor_versions WHERE rel_path=?",
                                (rel,)).fetchone()
        v = (row["v"] if row else 0) + 1
        host.update_file(rel, table="meta_editor_versions", set={"v": v}, dont_write=True)
        return v

    def _run(label, items, errors, fn):
        """! @brief Run fn(rel, abs) -> error or None over items: inline, or as a
        background job past BULK_INLINE_MAX files."""
        if len(items) <= BULK_INLINE_MAX:
            out = {}
            for rel, fp in items:
                try:
                    err = fn(rel, fp)
                except Exception as e:
                    host.logger.error(f"meta_editor {label} {rel}: {e}")
                    err = str(e)
                if err:
                    errors[rel] = err
                else:
                    out[rel] = True
            return jsonify({"success": not errors, "done": len(out), "errors": errors,
                            "versions": _versions(list(out))})
        jid = uuid.uuid4().hex[:12]
        job = {"id": jid, "label": label, "total": len(items), "done": 0, "errors": dict(errors),
               "running": True, "started": time.time(), "finished": 0.0}
        with jobs_lock:
            jobs[jid] = job
            for old in sorted(jobs.values(), key=lambda j: j["started"])[:-20]:
                jobs.pop(old["id"], None)

        def work():
            for rel, fp in items:
                try:
                    err = fn(rel, fp)
                except Exception as e:
                    host.logger.error(f"meta_editor {label} {rel}: {e}")
                    err = str(e)
                if err:
                    job["errors"][rel] = err
                job["done"] += 1
                if job["done"] % 10 == 0 or job["done"] == job["total"]:
                    host.set_status(f"{label}: {job['done']}/{job['total']}")
            job["running"] = False
            job["finished"] = time.time()
            bad = len(job["errors"])
            host.set_status(f"{label}: done ({job['total'] - bad} ok"
                            + (f", {bad} failed)" if bad else ")"))

        threading.Thread(target=work, name=f"meta_editor-{jid}", daemon=True).start()
        return jsonify({"success": True, "background": True, "job": dict(job)})

    def _versions(rels):
        if not rels:
            return {}
        out = {}
        db = host.db()
        for i in range(0, len(rels), 500):
            part = rels[i:i + 500]
            q = ("SELECT rel_path, v FROM meta_editor_versions WHERE rel_path IN (%s)"
                 % ",".join("?" * len(part)))
            out.update({r["rel_path"]: r["v"] for r in db.execute(q, part)})
        return out

    def _geo_refresh(rel, fp):
        geo = host.get_service("geo")
        if geo and callable(geo.get("refresh")):
            try:
                return geo["refresh"](rel, fp, force=True)
            except Exception as e:
                host.logger.warning(f"meta_editor: map refresh {rel}: {e}")
        return None

    def _location(fp):
        geo = host.get_service("geo")
        if host.media.is_video(fp) and geo:       # the map module reads a camera's own position too
            pos = geo["refresh"](core.rel(fp), fp)
        else:
            pos = geo_rw.read_location(fp)
        return {"lat": round(pos[0], 7), "lon": round(pos[1], 7)} if pos else {"lat": None, "lon": None}

    # -- location ----------------------------------------------------------
    def write_location(rel, fp, pos):
        """! @brief Set (pos = (lat, lon)) or clear (pos None) a file's GPS position."""
        if host.media.is_video(fp):
            r = host.update_file(rel, force=True) if not os.path.exists(os.path.splitext(fp)[0] + ".xmp") \
                else {"success": True}
            if r.get("success"):
                r = host.update_file(rel, xmp=geo_rw.xmp_patch(*pos) if pos else {
                    "Xmp.exif.GPSLatitude": None, "Xmp.exif.GPSLongitude": None})
            if not r.get("success"):
                return r.get("error") or "sidecar GPS write failed"
            left = _geo_refresh(rel, fp)
            return tr("msg.video_own_position") if left and not pos else None
        exif = geo_rw.exif_patch(*pos) if pos else {t: None for t in geo_rw.GPS_TAGS}
        r = host.update_file(rel, exif=exif)
        if not r.get("success"):
            return r.get("error") or "GPS write failed"
        rej = [x.get("tag") for x in (r.get("exif") or {}).get("rejected", [])]
        if pos and rej:
            return f"GPS not kept by this file format ({', '.join(rej)})"
        side = os.path.splitext(fp)[0] + ".xmp"
        if pos and os.path.exists(side):
            # the sidecar's exif:GPS* in XMP GPSCoordinate form, which readers parse
            r = host.update_file(rel, xmp=geo_rw.xmp_patch(*pos))
            if not r.get("success"):
                return r.get("error") or "sidecar GPS write failed"
        _geo_refresh(rel, fp)
        return None

    def api_location():
        data = request.get_json(silent=True) or {}
        got, err = _items(data, ("image", "video"))
        if err:
            return err
        items, errors = got
        if data.get("clear"):
            pos = None
        elif data.get("text") not in (None, ""):
            pos = geo_rw.parse(str(data.get("text")))
            if pos is None:
                return _bad(tr("msg.no_coords"))
        else:
            try:
                pos = (float(data.get("lat")), float(data.get("lon")))
            except (TypeError, ValueError):
                return _bad(tr("msg.latlon_required"))
            if not geo_rw.valid(*pos):
                return _bad(tr("msg.latlon_range"))
        return _run("Location", items, errors, lambda rel, fp: write_location(rel, fp, pos))

    # -- dates -------------------------------------------------------------
    def original_date(rel, fp):
        """! @brief (naive datetime, offset "+HH:MM" or "") of a file's original date, or
        (None, "") when it has none."""
        svc = host.get_service("metadata")
        read = svc.get("read_date") if isinstance(svc, dict) else getattr(svc, "read_date", None)
        if callable(read):
            try:
                got = read(fp) or {}
                dt = parse_datetime(got.get("datetime"))
                if dt:
                    return dt, parse_offset(got.get("offset")) or ""
            except Exception as e:
                host.logger.warning(f"meta_editor: metadata.read_date {rel}: {e}")
        exif = host.get_service("exif")
        if exif and callable(exif.get("read")):
            try:
                vals = {}
                for grp in exif["read"](fp).get("groups", []):
                    for f in grp.get("fields", []):
                        if f.get("present") and f.get("raw") not in (None, ""):
                            vals.setdefault(f["name"], f["raw"])
                for tag, off in (("DateTimeOriginal", "OffsetTimeOriginal"),
                                 ("CreateDate", "OffsetTimeDigitized"),
                                 ("DateTimeDigitized", "OffsetTimeDigitized")):
                    dt = parse_datetime(vals.get(tag))
                    if dt:
                        return dt, parse_offset(vals.get(off)) or ""
            except Exception as e:
                host.logger.warning(f"meta_editor: reading dates of {rel}: {e}")
        row = host.db().execute(
            "SELECT d_original_epoch, d_capture_epoch, d_actual_epoch, d_digitized_epoch "
            "FROM files WHERE rel_path=?", (rel,)).fetchone()
        for ep in (tuple(row) if row else ()):
            if ep:
                return datetime.fromtimestamp(float(ep), tz=timezone.utc).replace(tzinfo=None), ""
        return None, ""

    def _svc_set_date():
        svc = host.get_service("metadata")
        fn = svc.get("set_date") if isinstance(svc, dict) else getattr(svc, "set_date", None)
        return fn if callable(fn) else None

    def write_date(rel, fp, dt, offset):
        """! @brief Set a file's original date (DateTimeOriginal + OffsetTimeOriginal)."""
        svc = _svc_set_date()
        if svc is not None:
            out = svc(rel, dt, offset or None)
            if isinstance(out, dict) and not out.get("success", True):
                return out.get("error") or "date write failed"
            return None if out is not False else "date write failed"
        # no metadata service: EXIF when the schema lets us, else XMP exif:DateTimeOriginal
        exif = {"DateTimeOriginal": dt.strftime("%Y:%m:%d %H:%M:%S")}
        if offset:
            exif["OffsetTimeOriginal"] = offset
        r = host.update_file(rel, exif=exif)
        written = {w["tag"].split(".")[-1] for w in (r.get("exif") or {}).get("written", [])}
        if "DateTimeOriginal" not in written:
            iso = dt.strftime("%Y-%m-%dT%H:%M:%S") + (offset or "")
            r = host.update_file(rel, xmp={"Xmp.exif.DateTimeOriginal": iso})
            if not r.get("success"):
                return r.get("error") or "date write failed"
        epoch = (dt - _offset_delta(offset)).replace(tzinfo=timezone.utc).timestamp()
        host.update_file(rel, db={"d_original": dt.strftime("%Y-%m-%d"), "d_original_epoch": epoch},
                         dont_write=True)
        return None

    def api_dates():
        data = request.get_json(silent=True) or {}
        mode = data.get("mode")
        if mode not in ("set", "shift"):
            return _bad(tr("msg.mode_values"))
        got, err = _items(data)
        if err:
            return err
        items, errors = got
        offset = parse_offset(data.get("offset"))
        if offset is None:
            return _bad(tr("msg.offset_format"))
        if mode == "set":
            dt = parse_datetime(data.get("datetime"))
            if dt is None:
                return _bad(tr("msg.datetime_format"))
            return _run("Set date", items, errors, lambda rel, fp: write_date(rel, fp, dt, offset))
        try:
            delta = timedelta(seconds=float(data.get("shift_seconds")))
        except (TypeError, ValueError, OverflowError):
            return _bad(tr("msg.shift_required"))
        if not delta:
            return _bad(tr("msg.shift_zero"))

        def shift(rel, fp):
            cur, cur_off = original_date(rel, fp)
            if cur is None:
                return "no original date to shift"
            return write_date(rel, fp, cur + delta, offset or cur_off)
        return _run("Shift dates", items, errors, shift)

    # -- rotate ------------------------------------------------------------
    def _turn_video(rel, fp, op):
        """! @brief Turn a video's display matrix in a copy that then replaces the file.
        @return an error or None."""
        ext = os.path.splitext(fp)[1].lower()
        if op not in (6, 8):
            return tr("msg.video_mirror")
        if ext not in video_rotate.EXTS:
            return tr("msg.video_container", ext=ext)
        fd, tmp = tempfile.mkstemp(suffix=ext, prefix=".turn-", dir=os.path.dirname(fp))
        os.close(fd)
        try:
            shutil.copyfile(fp, tmp)
            video_rotate.rotate(tmp, 90 if op == 6 else 270)
            ok, err = core.move_file(rel, rel, content=tmp)
            return None if ok else err
        except video_rotate.RotateError as e:
            return str(e)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def turn(rel, fp, op):
        """! @brief Turn a file by `op` (an orientation applied to its displayed frame)."""
        if host.media.is_video(fp):
            err = _turn_video(rel, fp, op)
            if not err:
                _bump(rel)
            return err
        before = core.image_adjust(fp)["orientation"]
        new = common.orient_then(before, op)
        r = host.update_file(rel, exif={"Orientation": new})
        if not r.get("success"):
            return r.get("error") or "orientation write failed"
        if core.image_adjust(fp)["orientation"] != new:
            # the format kept no Orientation the decoder honours: undo, report
            host.update_file(rel, exif={"Orientation": before})
            return "this file format keeps no EXIF orientation"
        meta = core.read_metadata(fp)
        regions = meta.get("regions") or []
        pose = meta.get("pose") or {}
        turned = {}
        if regions:
            turned["regions"] = [turn_region(b, op) for b in regions]
        if pose.get("people"):
            turned["pose"] = turn_pose(pose, op)      # skeletons follow the picture
        if turned:
            host.update_file(rel, set=turned)
        if common.orient_swaps(op):
            row = host.db().execute("SELECT width, height FROM files WHERE rel_path=?",
                                    (rel,)).fetchone()
            if row and row["width"] and row["height"]:
                host.update_file(rel, db={"width": row["height"], "height": row["width"]},
                                 dont_write=True)
        _bump(rel)
        return None

    def api_rotate():
        data = request.get_json(silent=True) or {}
        op = _TURNS.get(str(data.get("direction") or "").lower())
        if op is None:
            return _bad(tr("msg.direction_values"))
        got, err = _items(data, ("image", "video"))
        if err:
            return err
        items, errors = got
        return _run("Rotate", items, errors, lambda rel, fp: turn(rel, fp, op))

    # -- crop --------------------------------------------------------------
    def write_crop(rel, fp, crop, angle=0.0):
        """! @brief Store a crop of the displayed frame (None resets) as crs:Crop*."""
        if crop is None:
            patch = {"Xmp.crs.HasCrop": "False", "Xmp.crs.CropTop": "0", "Xmp.crs.CropLeft": "0",
                     "Xmp.crs.CropBottom": "1", "Xmp.crs.CropRight": "1", "Xmp.crs.CropAngle": "0"}
        else:
            o = core.image_adjust(fp)["orientation"]
            raw = common.orient_rect(common.orient_inverse(o), crop)
            patch = {"Xmp.crs.HasCrop": "True",
                     "Xmp.crs.CropTop": f"{raw['top']:.6f}", "Xmp.crs.CropLeft": f"{raw['left']:.6f}",
                     "Xmp.crs.CropBottom": f"{raw['bottom']:.6f}",
                     "Xmp.crs.CropRight": f"{raw['right']:.6f}",
                     "Xmp.crs.CropAngle": f"{float(angle):.4f}"}
        r = host.update_file(rel, xmp=patch)
        if not r.get("success") or (r.get("xmp") or {}).get("skipped"):
            return r.get("error") or "crop write failed"
        _bump(rel)
        return None

    def api_crop():
        data = request.get_json(silent=True) or {}
        got, err = _items(data)
        if err:
            return err
        items, errors = got
        raw = data.get("crop")
        crop = None
        if raw is not None:
            try:
                l, t, r, b = (float(raw[k]) for k in ("left", "top", "right", "bottom"))
            except (KeyError, TypeError, ValueError):
                return _bad(tr("msg.crop_shape"))
            if not all(-1e-6 <= v <= 1 + 1e-6 for v in (l, t, r, b)):
                return _bad(tr("msg.crop_edges"))
            if r - l < 1e-3 or b - t < 1e-3:
                return _bad(tr("msg.crop_empty"))
            crop = common.clean_crop(raw)   # None: the whole frame, i.e. a reset
        try:
            angle = float(data.get("angle") or 0.0)
        except (TypeError, ValueError):
            return _bad(tr("msg.angle_number"))
        if abs(angle) > 45:
            return _bad(tr("msg.angle_range"))
        return _run("Crop", items, errors, lambda rel, fp: write_crop(rel, fp, crop, angle))

    # -- read / jobs -------------------------------------------------------
    def api_info():
        got, err = _items({"filename": request.args.get("filename") or ""}, ("image", "video"))
        if err:
            return err
        (items, _errors) = got
        rel, fp = items[0]
        adj = {"orientation": 1, "crop": None, "angle": 0.0} if host.media.is_video(fp) else core.image_adjust(fp)
        dt, off = original_date(rel, fp)
        return jsonify({"success": True, "filename": rel, **_location(fp),
                        "orientation": adj["orientation"], "crop": adj["crop"],
                        "angle": adj["angle"],
                        "date": dt.strftime("%Y-%m-%dT%H:%M:%S") if dt else None, "offset": off,
                        "version": _versions([rel]).get(rel, 0)})

    def api_job(job_id):
        job = jobs.get(job_id)
        if job is None:
            return _bad(tr("msg.no_such_job"), 404)
        return jsonify({"success": True, "job": dict(job, errors=dict(job["errors"]))})

    # -- gallery tiles: a version busts the browser's year-long thumbnail cache --
    def enrich(db, rel_paths):
        return {rel: {"thumb_v": v} for rel, v in _versions(list(rel_paths)).items()}

    def _on_deleted(rel_path):
        host.update_file(rel_path, table="meta_editor_versions", remove=True, dont_write=True)

    def _on_renamed(old_rel, new_rel):
        host.update_file(new_rel, table="meta_editor_versions", remove=True, dont_write=True,
                         commit=False)
        host.update_file(table="meta_editor_versions", where=("rel_path=?", (old_rel,)),
                         set={"rel_path": new_rel}, dont_write=True)

    host.register_file_enricher(enrich)
    host.on("file.deleted", _on_deleted)
    host.on("file.renamed", _on_renamed)

    # -- declared UI: the buttons every front end draws, the desktop's dialogs ------------
    def _declared(label, body, fn, kinds=("image",)):
        """! @brief Run fn(rel, abs) -> error or None over the button's file / selection
        through the core's bulk runner (its job is followed by every front end)."""
        got, err = _items(body or {}, kinds)
        if err:
            return err
        items, errors = got

        def work(item, job):
            e = fn(*item)
            if e:
                job["errors"].append(f"{item[0]}: {e}")
                return False
            return True
        return core.bulk_reply(core.run_bulk(label, items, work, audit_action="meta_" + label.lower(),
                                             errors=[f"{k}: {v}" for k, v in errors.items()]))

    def rotate_run(direction):
        op = _TURNS[direction]
        return lambda body: _declared("Rotate", body, lambda rel, fp: turn(rel, fp, op), ("image", "video"))

    def location_run(body):
        b = body or {}
        if b.get("clear"):
            pos = None
        elif str(b.get("text") or "").strip():
            pos = geo_rw.parse(str(b["text"]))
            if pos is None:
                return {"success": False, "error": tr("msg.no_coords")}
        else:
            try:
                pos = (float(b.get("lat")), float(b.get("lon")))
            except (TypeError, ValueError):
                return {"success": False, "error": tr("msg.latlon_required")}
            if not geo_rw.valid(*pos):
                return {"success": False, "error": tr("msg.latlon_range")}
        return _declared("Location", b, lambda rel, fp: write_location(rel, fp, pos), ("image", "video"))

    def location_view():
        names = ui.arg_list(request.args, "filenames") or [request.args.get("filename") or ""]
        names = [n for n in names if n]
        # the panel stays open from file to file: each view empties what was typed for the last
        blank = {"lat": "", "lon": "", "text": ""}
        if len(names) != 1:
            return {"view": {"lines": [ui_tr("location_of", "Location of {n} files", n=len(names))] if names else [],
                             "forms": {"where": {"values": blank}}}}
        fp = host.safe_path(host.media_dir, names[0])
        pos = _location(fp) if fp and os.path.isfile(fp) else {"lat": None, "lon": None}
        cur = f"{pos['lat']}, {pos['lon']}" if pos["lat"] is not None else ui_tr("none", "none")
        return {"view": {"lines": [ui_tr("current", "Current:") + " " + cur],
                         "forms": {"where": {"values": dict(blank, **{k: v for k, v in pos.items() if v is not None})}}}}

    def dates_run(body):
        b = body or {}
        offset = parse_offset(b.get("offset"))
        if offset is None:
            return {"success": False, "error": tr("msg.offset_format")}
        if b.get("mode") == "shift":
            secs = (-1 if b.get("sign") == "-" else 1) * sum(
                float(b.get(k) or 0) * m for k, m in (("days", 86400), ("hours", 3600), ("minutes", 60), ("seconds", 1)))
            if not secs:
                return {"success": False, "error": tr("msg.shift_zero")}
            delta = timedelta(seconds=secs)

            def shift(rel, fp):
                cur, cur_off = original_date(rel, fp)
                if cur is None:
                    return "no original date to shift"
                return write_date(rel, fp, cur + delta, offset or cur_off)
            return _declared("Shift dates", b, shift)
        dt = parse_datetime(b.get("datetime"))
        if dt is None:
            return {"success": False, "error": tr("msg.datetime_format")}
        return _declared("Set date", b, lambda rel, fp: write_date(rel, fp, dt, offset))

    def crop_view():
        fp = host.safe_path(host.media_dir, request.args.get("filename") or "")
        if not fp or not os.path.isfile(fp):
            return {"view": {"lines": []}}
        c = core.image_adjust(fp)["crop"] or {"left": 0, "top": 0, "right": 1, "bottom": 1}
        pct = {k: round(float(c[k]) * 100, 2) for k in ("left", "top", "right", "bottom")}
        return {"view": {"lines": ["{left}% .. {right}% across, {top}% .. {bottom}% down".format(**pct)],
                         "forms": {"crop": {"values": pct}}}}

    def crop_run(reset):
        def run(body):
            b = body or {}
            if reset:
                crop = None
            else:
                try:
                    raw = {k: float(b.get(k)) / 100 for k in ("left", "top", "right", "bottom")}
                except (TypeError, ValueError):
                    return {"success": False, "error": tr("msg.crop_shape")}
                if not all(-1e-6 <= v <= 1 + 1e-6 for v in raw.values()):
                    return {"success": False, "error": tr("msg.crop_edges")}
                if raw["right"] - raw["left"] < 1e-3 or raw["bottom"] - raw["top"] < 1e-3:
                    return {"success": False, "error": tr("msg.crop_empty")}
                crop = common.clean_crop(raw)
            return _declared("Crop", b, lambda rel, fp: write_crop(rel, fp, crop))
        return run

    def ui_tr(key, default, **params):
        return host.core.t("meta_editor.ui." + key, default, **params)

    pct = dict(min=0, max=100, step=0.5)
    host.add_panel("meta_location", ui_tr("location", "Location"), place="controls", feature=FEATURE, web=False,
                   blocks=[ui.status(location_view, id="now"),
                           ui.form("where", [ui.field("lat", ui_tr("latitude", "Latitude"), placeholder="48.8584"),
                                             ui.field("lon", ui_tr("longitude", "Longitude"), placeholder="2.2945"),
                                             ui.field("text", ui_tr("paste_hint", "Paste a position or map link"))],
                                   actions=[ui.action("save", core.t("common.save", "Save"), run=location_run,
                                                      variant="primary", on_done="clear"),
                                            ui.action("clear", ui_tr("clear_location", "Clear location"),
                                                      run=lambda b: location_run(dict(b or {}, clear=True)),
                                                      variant="danger", on_done="clear",
                                                      confirm=ui_tr("clear_location", "Clear location") + "?")])])
    host.add_panel("meta_dates", ui_tr("date_taken", "Date taken"), place="dialog", feature=FEATURE, web=False,
                   blocks=[ui.text(ui_tr("dates_hint", "Writes DateTimeOriginal (and its offset) into each file.")),
                           ui.form("dates", [
                               ui.field("mode", "", "select", default="set",
                                        options=[["set", ui_tr("set_to", "Set to")],
                                                 ["shift", ui_tr("shift_by", "Shift each by")]]),
                               ui.field("datetime", ui_tr("date_time", "Date and time"),
                                        placeholder="2024-07-01 14:30:00", show=[["mode", ["set"]]]),
                               ui.field("offset", ui_tr("utc_offset", "UTC offset"), placeholder="+02:00"),
                               ui.field("sign", "", "select", default="+", options=[["+", "+"], ["-", "-"]],
                                        show=[["mode", ["shift"]]]),
                               ui.field("days", ui_tr("days", "Days"), "number", default=0, min=0,
                                        show=[["mode", ["shift"]]]),
                               ui.field("hours", ui_tr("hours", "Hours"), "number", default=0, min=0,
                                        show=[["mode", ["shift"]]]),
                               ui.field("minutes", ui_tr("minutes", "Minutes"), "number", default=0, min=0,
                                        show=[["mode", ["shift"]]]),
                               ui.field("seconds", ui_tr("seconds", "Seconds"), "number", default=0, min=0,
                                        show=[["mode", ["shift"]]]),
                           ], actions=[ui.action("apply", core.t("common.apply", "Apply"), run=dates_run,
                                                 variant="primary", on_done="close")])])
    host.add_panel("meta_crop", ui_tr("btn.crop", "Crop"), place="dialog", feature=FEATURE, web=False, blocks=[
        ui.status(crop_view, id="now"),
        ui.form("crop", [ui.field("left", "Left %", "number", **pct), ui.field("top", "Top %", "number", **pct),
                         ui.field("right", "Right %", "number", **pct),
                         ui.field("bottom", "Bottom %", "number", **pct)],
                actions=[ui.action("apply", core.t("common.apply", "Apply"), run=crop_run(False), variant="primary",
                                   on_done="close"),
                         ui.action("reset", ui_tr("reset", "Reset"), run=crop_run(True), on_done="close",
                                   title=ui_tr("reset_title", "Remove the crop"))])])

    # the buttons (meta_editor.js keeps the web's own dialogs: the Leaflet map, the crop drawn on
    # the picture; the desktop app opens the panels above: Location in its right pane)
    for area, needs, side, label, key in (("edit_tools", "file", "left", "\u21ba", "rotate_left"),
                                          ("edit_tools", "file", "right", "\u21bb", "rotate_right"),
                                          ("gallery_bulk", "selection", "left", "\u21ba", "rotate_sel_left"),
                                          ("gallery_bulk", "selection", "right", "\u21bb", "rotate_sel_right")):
        host.add_button(area, key, label, run=rotate_run(side), needs=needs, feature=FEATURE,
                        title=ui_tr("btn." + key, key), on_done="refile" if needs == "file" else "reload",
                        kinds=("image", "video") if needs == "file" else None)
    host.add_button("edit_tools", "crop", ui_tr("btn.crop", "Crop"), needs="file", feature=FEATURE,
                    title=ui_tr("btn.crop_title", "Crop"), web_call="metaCropStart()", desktop="meta_crop",
                    kinds=("image",))
    host.add_button("edit_tools", "location", ui_tr("location", "Location"), needs="file", feature=FEATURE,
                    title=ui_tr("btn.location_title", "Where this was taken"),
                    web_call="metaLocation('current')", desktop="meta_location", kinds=("image", "video"))
    host.add_button("gallery_bulk", "date", ui_tr("btn.date", "Date..."), needs="selection", feature=FEATURE,
                    title=ui_tr("btn.date_title", "Set or shift the date taken"),
                    web_call="metaDates('selection')", desktop="meta_dates")
    host.add_button("gallery_bulk", "location_sel", ui_tr("btn.location_sel", "Location..."), needs="selection",
                    feature=FEATURE, title=ui_tr("btn.location_sel_title", "Set or clear the location"),
                    web_call="metaLocation('selection')", desktop="meta_location")

    host.add_route("/api/meta_editor/info", api_info, feature=FEATURE)
    host.add_route("/api/meta_editor/job/<job_id>", api_job, feature=FEATURE)
    host.add_route("/api/meta_editor/location", api_location, methods=["POST"], feature=FEATURE,
                   level="write", action="meta_location", fields=("filenames", "lat", "lon", "clear"))
    host.add_route("/api/meta_editor/dates", api_dates, methods=["POST"], feature=FEATURE,
                   level="write", action="meta_dates",
                   fields=("filenames", "mode", "datetime", "offset", "shift_seconds"))
    host.add_route("/api/meta_editor/rotate", api_rotate, methods=["POST"], feature=FEATURE,
                   level="write", action="meta_rotate", fields=("filenames", "direction"))
    host.add_route("/api/meta_editor/crop", api_crop, methods=["POST"], feature=FEATURE,
                   level="write", action="meta_crop", fields=("filenames", "filename", "crop"))
    host.add_asset("meta_editor.js")
    host.add_asset("meta_editor.css", kind="css")
    host.provide_service("meta_editor", {"write_location": write_location, "write_date": write_date,
                                         "turn": turn, "write_crop": write_crop,
                                         "original_date": original_date})