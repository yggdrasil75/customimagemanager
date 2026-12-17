"""! @file
@brief export module - Save As / Export.

POST /api/export {files:[rel,...] | album:name, format:"jpg"|"png"|"original"|"jxl"}
-> one file download, or a .zip when there is more than one item (or format is
jxl, which always ships the .jxl + its .xmp sidecar).

jpg/png: pixels via the core converter, then the resolved XMP packet (the metadata
service's `xmp_packet`: the sidecar's, else the embedded one) is embedded into the
exported copy with pyexiv2 (our private mm:* blobs are stripped; whatever else exiv2 can't
take is simply dropped). The pixels come out upright and cropped: a still with a
crs: crop, or a JXL turned by its sidecar's Orientation, is decoded by the core
(which applies the orientation) and cut to the crop, so the embedded packet
drops tiff:Orientation and the crs: crop that the pixels already carry out. original: non-JXL files are copied as-is; a JXL that
carries JPEG-reconstruction data is turned back into the original JPEG by
djxl, anything else becomes a lossless PNG.
"""

import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile

from flask import request, jsonify, send_file

import common
from optional_deps import optional_import

pyexiv2, _HAVE_PYEXIV2 = optional_import("pyexiv2")
PILImage, _HAVE_PIL = optional_import("PIL.Image")

MANIFEST = {
    "id":          "export",
    "name":        "Export / Save As",
    "version":     "1.0.2",
    "description": "Export images (and albums) as jpg / png / original / jxl+xmp.",
    "core":        False,
    "requires":    ["metadata"],
    "after":       ["albums"],      # exporting an album needs it; files export without
    "pip":         [],
}

FORMATS = ("jpg", "png", "original", "jxl")
## @brief The permission exporting needs at read (a download makes nothing in the library).
FEATURE = "export"

## @brief Properties the exported pixels already apply: an embedded copy would turn /
# crop them a second time in a viewer that honours them.
_APPLIED = re.compile(
    r'\s(?:tiff:Orientation|crs:(?:HasCrop|CropTop|CropLeft|CropBottom|CropRight|CropAngle))="[^"]*"'
    r'|<(tiff:Orientation|crs:(?:HasCrop|CropTop|CropLeft|CropBottom|CropRight|CropAngle))>[^<]*</\1>')


def _embed_xmp(host, src, out):
    """! @brief Write the file's resolved XMP (the metadata service's `xmp_packet`) into
    `out`, an exported copy outside the library, minus our private mm:* blobs and the
    orientation / crop the exported pixels already apply."""
    meta = host.get_service("metadata")
    if not _HAVE_PYEXIV2 or meta is None:
        return
    xml = meta.xmp_packet(src)
    if not xml:
        return
    xml = re.sub(r"<mm:(\w+)>.*?</mm:\1>", "", xml, flags=re.S)
    xml = _APPLIED.sub("", xml)
    try:
        with pyexiv2.Image(out) as img:
            img.modify_raw_xmp(xml)
    except Exception as e:                      # unsupported bits: dropped, not fatal
        host.logger.warning(f"export: xmp embed into {out}: {e}")


def _export_adjusted(host, fp, out, fmt):
    """! @brief Write a still that has a crop, or a JXL turned by its sidecar, upright
    and cropped to `out` (jpg / png). @return False when it has neither (use the
    plain converter)."""
    if not _HAVE_PIL or host.media.kind(fp) != "image":
        return False
    adj = host.core.image_adjust(fp)
    turned = fp.lower().endswith(".jxl") and adj["orientation"] != 1
    if not (adj["crop"] or turned):
        return False
    img = host.core.read_image(fp)          # decoded with the orientation applied
    if img is None:
        raise RuntimeError(f"{os.path.basename(fp)}: could not decode")
    im = PILImage.fromarray(common.crop_array(img, adj["crop"]))
    if fmt == "jpg":
        im.convert("RGB").save(out, format="JPEG", quality=95)
    else:
        im.save(out, format="PNG")
    return True


def _export_one(host, fp, fmt, tmp):
    """! @brief Produce the export of `fp` in `tmp`. Returns [(arcname, abs_path), ...]."""
    base = os.path.splitext(os.path.basename(fp))[0]
    ext = os.path.splitext(fp)[1].lower()
    is_jxl = ext == ".jxl"
    if fmt == "jxl":
        side = os.path.splitext(fp)[0] + ".xmp"
        out = [(os.path.basename(fp), fp)]
        if os.path.exists(side):
            out.append((os.path.basename(side), side))
        return out
    if fmt == "original":
        if not is_jxl:
            return [(os.path.basename(fp), fp)]
        with open(fp, "rb") as f:
            head = f.read(1 << 20)
        if b"jbrd" in head and shutil.which("djxl"):
            out = os.path.join(tmp, base + ".jpg")
            r = subprocess.run(["djxl", fp, out], capture_output=True, text=True)
            if r.returncode == 0 and os.path.exists(out):
                return [(base + ".jpg", out)]
        fmt = "png"
    out = os.path.join(tmp, base + "." + fmt)
    if not _export_adjusted(host, fp, out, fmt):
        enc = host.get_service("encoding")
        err = enc.convert_image(fp, out) if enc is not None else "the encoding module is not loaded"
        if err:
            raise RuntimeError(f"{os.path.basename(fp)}: {err}")
    _embed_xmp(host, fp, out)
    return [(base + "." + fmt, out)]


def register(host):
    core = host.core
    host.register_feature(FEATURE, "Export / Save As (download copies)", section="library",
                          section_label="Library maintenance", default="write")

    def api_export():
        data = request.get_json(force=True, silent=True) or {}
        return _export(data.get("format"), data.get("album"), data.get("files"))

    def _export(fmt, album, files):
        """! @brief The exported file (or zip) as a response, or a JSON error."""
        fmt = (fmt or "jpg").lower()
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt not in FORMATS:
            return jsonify({"success": False, "error": f"format must be one of {FORMATS}"}), 400
        album = album or ""
        files = list(files or [])
        if album:
            als = host.get_service("albums")
            files = als.members(album, sort="added") if als is not None and als.level(album) else []
        if not files:
            return jsonify({"success": False, "error": core.t("export.msg.nothing", None)}), 400
        tmp = tempfile.mkdtemp(prefix="cim-export-")
        try:
            items = []
            for rel in files:
                fp, err = core.resolve_media(rel)
                if err:
                    return err
                if not host.check_path(core.rel(fp)):
                    return jsonify({"success": False, "error": core.t("errors.file_not_found", None)}), 404
                items.extend(_export_one(host, fp, fmt, tmp))
            if len(items) == 1:
                name, path = items[0]
                with open(path, "rb") as f:
                    buf = io.BytesIO(f.read())
                return send_file(buf, as_attachment=True, download_name=name)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for name, path in items:
                    z.write(path, name)
            buf.seek(0)
            zname = (album or (os.path.splitext(os.path.basename(files[0]))[0]
                               if len(files) == 1 else "export")) + ".zip"
            return send_file(buf, as_attachment=True, download_name=zname)
        except Exception as e:
            host.logger.error(f"export: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    host.add_route("/api/export", api_export, methods=["POST"], feature=FEATURE)

    # The export control, declared: [format][Export] on the open image, the
    # selection and the open album. Each button posts {option, filename |
    # filenames | album}; api_export's reply (a file) is downloaded as is.
    def _button(body):
        return _export(body.get("option"), body.get("album"),
                       body.get("filenames") or ([body["filename"]] if body.get("filename") else []))
    opts = [{"value": "jpg", "label": "jpg"}, {"value": "png", "label": "png"},
            {"value": "original", "label": "original"}, {"value": "jxl", "label": "jxl+xmp"}]
    targets = [("editor_actions", "file"), ("gallery_bulk", "selection")]
    if host.get_service("albums") is not None:
        targets.append(("album_tools", "album"))
    for area, needs in targets:
        host.add_button(area, "export_" + needs, "\u2b07 Export", run=_button, needs=needs, variant="ok",
                        level="read", options=opts, title="Download in the picked format (several files: a zip)")