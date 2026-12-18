"""! @file
@brief Image tools: actions that change a picture's pixels without a model (posterize, a
color filter, an adjustment, blur / sharpen, auto contrast). Each is a preset kind: a
user makes "Posterize (4 levels)" or "Sepia" in Settings -> Actions and runs it like any
action, on the open file or on a selection.

The result is stored as a new version of the file through the revisions module (the
Versions tab restores the earlier one); while that module is off, or with Settings ->
Actions -> "Image tool results" set to copies, as a copy beside the original. Either
way the file's metadata comes along: every embedded block (metadata service
copy_embedded) and the sidecar.

The pixels are worked on upright (as the viewer shows them), then turned back into the
file's stored frame, so the file keeps its orientation and a stored crop (measured in
that frame) still fits. None of the tools changes the picture's size.
"""

import os
import tempfile
import uuid

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

## @brief Formats the tools write back (anything else is refused: a video, a raw, an svg).
WRITABLE = {".jxl", ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}
_PIL_FORMAT = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
               ".tif": "TIFF", ".tiff": "TIFF", ".bmp": "BMP"}

## @brief Options of the color filter / adjust / blur / auto kinds ([value, label]).
COLOR_OPTIONS = [["grayscale", "Black & white"], ["sepia", "Sepia"], ["invert", "Invert"],
                 ["warm", "Warm"], ["cool", "Cool"], ["vivid", "Vivid"], ["muted", "Muted"]]
ADJUST_OPTIONS = [["brightness", "Brightness"], ["contrast", "Contrast"],
                  ["saturation", "Saturation"], ["sharpness", "Sharpness"]]
BLUR_OPTIONS = [["gaussian", "Gaussian"], ["box", "Box"], ["median", "Median (noise)"]]
AUTO_OPTIONS = [["autocontrast", "Auto contrast"], ["equalize", "Equalize"]]


# -- orientation (EXIF 1-8): the stored frame <-> upright ----------------------------
def _apply_orient(img, o):
    """! @brief The EXIF transform for `o` (what a viewer does to the stored frame)."""
    o = int(o or 1)
    t = (lambda a: np.transpose(a, (1, 0, 2)) if a.ndim == 3 else a.T)
    ops = {1: lambda a: a, 2: lambda a: a[:, ::-1], 3: lambda a: a[::-1, ::-1], 4: lambda a: a[::-1],
           5: t, 6: lambda a: np.rot90(a, -1), 7: lambda a: np.rot90(a[:, ::-1], -1),
           8: lambda a: np.rot90(a, 1)}
    return np.ascontiguousarray(ops.get(o, ops[1])(img))


def _undo_orient(img, o):
    """! @brief Upright pixels back into the stored frame of a file with orientation `o`."""
    o = int(o or 1)
    t = (lambda a: np.transpose(a, (1, 0, 2)) if a.ndim == 3 else a.T)
    inv = {1: lambda a: a, 2: lambda a: a[:, ::-1], 3: lambda a: a[::-1, ::-1], 4: lambda a: a[::-1],
           5: t, 6: lambda a: np.rot90(a, 1), 7: lambda a: np.rot90(a, 1)[:, ::-1],
           8: lambda a: np.rot90(a, -1)}
    return np.ascontiguousarray(inv.get(o, inv[1])(img))


# -- the pixel operations (PIL in, PIL out; size kept) -------------------------------
def _clamp(v, lo, hi, dflt):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return dflt


def _keep_alpha(im, fn):
    """! @brief fn on the color channels; an alpha channel is kept as it was."""
    if im.mode == "RGBA":
        rgb, a = im.convert("RGB"), im.getchannel("A")
        out = fn(rgb).convert("RGB")
        out.putalpha(a)
        return out
    return fn(im.convert("RGB"))


def _mix(a, b, strength):
    """! @brief b over a at `strength` (0..1)."""
    return b if strength >= 1 else Image.blend(a, b.convert(a.mode), strength)


def posterize(im, params):
    levels = int(_clamp(params.get("value"), 2, 64, 4))
    bits = max(1, min(8, int(np.ceil(np.log2(levels)))))

    def go(rgb):
        if levels in (2, 4, 8, 16, 32, 64):
            return ImageOps.posterize(rgb, bits)
        a = np.asarray(rgb).astype(np.float32) / 255.0
        q = np.round(a * (levels - 1)) / (levels - 1)
        return Image.fromarray((q * 255).astype(np.uint8))
    return _keep_alpha(im, go)


def color_filter(im, params):
    mode = params.get("option") or "grayscale"
    strength = _clamp(params.get("value"), 0, 100, 100) / 100.0

    def go(rgb):
        if mode == "grayscale":
            out = ImageOps.grayscale(rgb).convert("RGB")
        elif mode == "sepia":
            g = np.asarray(ImageOps.grayscale(rgb)).astype(np.float32)
            out = Image.fromarray(np.clip(np.stack([g * 1.07 + 20, g * 0.95 + 8, g * 0.72], -1), 0, 255)
                                  .astype(np.uint8))
        elif mode == "invert":
            out = ImageOps.invert(rgb)
        elif mode in ("warm", "cool"):
            a = np.asarray(rgb).astype(np.float32)
            gain = np.array([1.12, 1.03, 0.86] if mode == "warm" else [0.88, 1.0, 1.14], np.float32)
            out = Image.fromarray(np.clip(a * gain, 0, 255).astype(np.uint8))
        elif mode == "vivid":
            out = ImageEnhance.Color(rgb).enhance(1.6)
        elif mode == "muted":
            out = ImageEnhance.Color(rgb).enhance(0.5)
        else:
            raise ValueError(f"unknown filter {mode!r}")
        return _mix(rgb, out, strength)
    return _keep_alpha(im, go)


def adjust(im, params):
    what = params.get("option") or "contrast"
    amount = _clamp(params.get("value"), -100, 100, 20) / 100.0
    enh = {"brightness": ImageEnhance.Brightness, "contrast": ImageEnhance.Contrast,
           "saturation": ImageEnhance.Color, "sharpness": ImageEnhance.Sharpness}.get(what)
    if enh is None:
        raise ValueError(f"unknown adjustment {what!r}")
    return _keep_alpha(im, lambda rgb: enh(rgb).enhance(max(0.0, 1.0 + amount)))


def blur(im, params):
    how = params.get("option") or "gaussian"
    r = _clamp(params.get("value"), 0.5, 50, 2)
    flt = {"gaussian": ImageFilter.GaussianBlur(r), "box": ImageFilter.BoxBlur(r),
           "median": ImageFilter.MedianFilter(max(3, int(r) * 2 + 1))}.get(how)
    if flt is None:
        raise ValueError(f"unknown blur {how!r}")
    return _keep_alpha(im, lambda rgb: rgb.filter(flt))


def sharpen(im, params):
    pct = int(_clamp(params.get("value"), 10, 500, 120))
    return _keep_alpha(im, lambda rgb: rgb.filter(ImageFilter.UnsharpMask(radius=2, percent=pct, threshold=3)))


def auto(im, params):
    how = params.get("option") or "autocontrast"
    if how == "equalize":
        return _keep_alpha(im, ImageOps.equalize)
    if how == "autocontrast":
        return _keep_alpha(im, lambda rgb: ImageOps.autocontrast(rgb, cutoff=1))
    raise ValueError(f"unknown auto tool {how!r}")


def run_op(op, rgb, params):
    """! @brief One tool on a decoded picture (uint8 gray / RGB / RGBA): the new pixels,
    same size and channels."""
    im = Image.fromarray(rgb)
    if im.mode == "L":
        im = im.convert("RGB")
    out = op(im, params or {})
    arr = np.asarray(out)
    if rgb.ndim == 2:
        arr = np.asarray(out.convert("L"))
    return arr


# -- storing the result ----------------------------------------------------------------
class Writer:
    """! @brief Stores a tool's pixels as a new version of the file, or as a copy."""

    def __init__(self, host, tr):
        self.host, self.tr = host, tr

    def check(self, fp):
        """! @brief None when the tools can change this file, else the reason."""
        media = self.host.media
        ext = os.path.splitext(fp)[1].lower()
        if media.kind(fp) != "image" or ext not in WRITABLE or media.is_raw(fp) or media.is_svg(fp):
            return self.tr("msg.not_editable", ext=ext or "?")
        if ext == ".jxl" and media.is_animated_jxl(fp):
            return self.tr("msg.animated")
        if ext in (".webp", ".png") and media.is_animated_input(fp):
            try:
                with Image.open(fp) as im:
                    if getattr(im, "n_frames", 1) > 1:
                        return self.tr("msg.animated")
            except Exception:
                pass
        return None

    def _encode(self, fp, pixels, ext, orientation):
        """! @brief The pixels as a temp file in `ext`'s format with fp's embedded metadata.
        @return (path, error)."""
        host = self.host
        tmp_dir = os.path.join(host.media_dir, ".cim", "actions_tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        out = os.path.join(tmp_dir, uuid.uuid4().hex + ext)
        im = Image.fromarray(pixels)
        if ext == ".jxl":
            enc = host.get_service("encoding")
            if not enc:
                return None, self.tr("msg.no_encoder")
            fd, png = tempfile.mkstemp(suffix=".png", dir=tmp_dir)
            os.close(fd)
            try:
                im.save(png, "PNG", compress_level=1)
                err = enc.encode_jxl(png, out, False, int(host.config.get("cjxl_threads") or 1))
            finally:
                if os.path.exists(png):
                    os.remove(png)
            if err:
                return None, err
        else:
            fmt = _PIL_FORMAT[ext]
            if fmt == "JPEG" and im.mode == "RGBA":
                im = im.convert("RGB")
            kw = {"quality": 95} if fmt in ("JPEG", "WEBP") else {}
            im.save(out, fmt, **kw)
        md = host.get_service("metadata")
        if md is not None and getattr(md, "copy_embedded", None):
            try:
                # a JXL keeps its turn in the sidecar: its codestream is written plain
                md.copy_embedded(fp, out, pixels.shape[1], pixels.shape[0],
                                 orientation=1 if ext == ".jxl" else orientation)
            except TypeError:                     # an older metadata service
                md.copy_embedded(fp, out, pixels.shape[1], pixels.shape[0])
        return out, None

    def store(self, fp, upright, label):
        """! @brief The tool's upright pixels into the library.
        @return {"success", "message", "rel"} or {"success": False, "error"}."""
        host, core = self.host, self.host.core
        rel = core.rel(fp)
        ext = os.path.splitext(fp)[1].lower()
        orientation = int((core.image_adjust(fp) or {}).get("orientation") or 1)
        pixels = _undo_orient(upright, orientation)
        out, err = self._encode(fp, pixels, ext, orientation)
        if err:
            return {"success": False, "error": err}
        try:
            revisions = host.get_service("revisions")
            if host.config.get("actions_tool_output", "version") == "version" and revisions:
                res = revisions["new_version"](rel, out, label)
                if not res.get("success"):
                    return res
                return {"success": True, "rel": rel,
                        "message": self.tr("msg.new_version", tool=label, rev=res.get("rev"))}
            folder, base = os.path.split(rel)
            stem = os.path.splitext(base)[0]
            slug = "".join(c if c.isalnum() else "_" for c in label.lower()).strip("_")[:24] or "edit"
            for n in range(1, 1000):
                name = f"{stem}_{slug}{'' if n == 1 else '_' + str(n)}{ext}"
                new_rel = "/".join(p for p in (folder, name) if p)
                if not os.path.exists(os.path.join(host.media_dir, new_rel)):
                    break
            ok, err = core.copy_file(rel, new_rel, content=out)
            if not ok:
                return {"success": False, "error": err or self.tr("msg.copy_failed")}
            return {"success": True, "rel": new_rel, "message": self.tr("msg.copied", tool=label, name=name)}
        finally:
            if out and os.path.exists(out):
                os.remove(out)


## @brief The kinds this module registers: kind -> (op, group, options, value spec).
KINDS = {
    "posterize": (posterize, None, None,
                  {"label": "Levels per channel", "kind": "number", "default": 4, "min": 2, "max": 64, "step": 1}),
    "color": (color_filter, COLOR_OPTIONS, "Filter",
              {"label": "Strength (%)", "kind": "number", "default": 100, "min": 0, "max": 100, "step": 5}),
    "adjust": (adjust, ADJUST_OPTIONS, "What to change",
               {"label": "Amount (-100 to 100)", "kind": "number", "default": 20, "min": -100, "max": 100, "step": 5}),
    "blur": (blur, BLUR_OPTIONS, "Type",
             {"label": "Radius (px)", "kind": "number", "default": 2, "min": 0.5, "max": 50, "step": 0.5}),
    "sharpen": (sharpen, None, None,
                {"label": "Amount (%)", "kind": "number", "default": 120, "min": 10, "max": 500, "step": 10}),
    "auto": (auto, AUTO_OPTIONS, "Method", None),
}

## @brief Presets offered once: (kind, id, name, option, value).
DEFAULTS = [
    ("posterize", "posterize4", "Posterize (4 levels)", "", 4),
    ("color", "bw", "Black & white", "grayscale", 100),
    ("color", "sepia", "Sepia", "sepia", 100),
    ("color", "invert", "Invert colors", "invert", 100),
    ("color", "warm", "Warm filter", "warm", 100),
    ("color", "cool", "Cool filter", "cool", 100),
    ("auto", "autocontrast", "Auto contrast", "autocontrast", ""),
    ("sharpen", "sharpen", "Sharpen", "", 120),
    ("blur", "soften", "Soften", "gaussian", 2),
]
