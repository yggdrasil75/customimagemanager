"""! @file
@brief The true originals behind a library file: what it was before the app changed it.

Several things replace a file's bytes and keep the old ones: a developed camera raw
(Settings -> Media "Keep the original raw"), a re-encode or a split into streams ("keep
originals": .cim/reencoded), an upscale in place (.cim/upscale_originals), and whatever
another module keeps (the file.originals event: the revisions module's first version).
This file copies, links and finds them; every "original" a front end shows or downloads
comes from find().

The link from a file to its kept copy is in the file's own data (Xmp.cim.Data, key
"encoding": {"original": "<store>/<rel>"}), so it follows renames and outlives the DB. A copy
made before links were written is found by its name (same folder and stem) and linked when
its file is renamed.
"""
import hashlib
import io
import os
import re
import shutil
import tempfile
import time
from urllib.parse import urlencode

from flask import jsonify, request, send_file

from modules import ui_kit as ui
from optional_deps import optional_import

# the ultralight install has no OpenCV: the view of a kept original is encoded with Pillow then
cv2, _HAVE_CV2 = optional_import("cv2", quiet=True)
Image, _HAVE_PIL = optional_import("PIL.Image", quiet=True)

## @brief Where replaced files are kept, under the media folder, and what put them there.
STORES = {".cim/reencoded": "reencoded", ".cim/upscale_originals": "upscaled"}
KEY = "encoding"
FEATURE = "tab.gallery"


class Originals:
    """! @brief Keep, link and find the originals of library files."""

    def __init__(self, host, develop_raw):
        self.host = host
        self.develop_raw = develop_raw

    # -- keeping ---------------------------------------------------------------------------
    def _linked(self, rel):
        """! @brief (link, abs path) of the copy the file's own data names, or (None, None).
        The data may come from an uploaded sidecar, so a link only reaches into the stores,
        and only to the copy of a file the requester may see."""
        data = self.host.core.file_data(rel, KEY)
        link = data.get("original") if isinstance(data, dict) else None
        if not isinstance(link, str):
            return None, None
        for store in STORES:
            if link.startswith(store + "/"):
                inner = link[len(store) + 1:]
                fp = self.host.safe_path(os.path.join(self.host.media_dir, store), inner)
                if fp and os.path.isfile(fp) and self.host.check_path(inner):
                    return link, fp
        return None, None

    def keep(self, rel, abs_path, store):
        """! @brief Copy a file about to be replaced into `store` (a STORES key). A copy
        already there is never overwritten: it may be the only original of something.
        @return the copy's path under the media folder, for link()."""
        link = f"{store}/{rel}"
        if os.path.exists(os.path.join(self.host.media_dir, link)):
            if self._linked(rel)[0] == link:
                return link                       # the true original is there already
            base, ext = os.path.splitext(link)
            link = f"{base}.{time.time_ns()}{ext}"
        dst = os.path.join(self.host.media_dir, link)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(abs_path, dst)
        return link

    def link(self, rel, link):
        """! @brief Note in a file's data which copy is its original; the first one stays (a
        second re-encode's source is not the original)."""
        if not link or self._linked(rel)[0]:
            return
        data = self.host.core.file_data(rel, KEY)
        try:
            self.host.core.set_file_data(rel, KEY, dict(data if isinstance(data, dict) else {}, original=link))
        except Exception as e:                    # the copy is kept either way
            self.host.logger.warning(f"originals: linking {rel} to {link}: {e}")

    def _by_name(self, rel):
        """! @brief [(link, abs path)] of copies without a link: the same folder, stem and
        media kind (a photo and a clip may share a stem)."""
        out = []
        kind = self.host.media.kind(rel)
        stem = os.path.splitext(os.path.basename(rel))[0]
        name_re = re.compile(re.escape(stem) + r"(\.\d{9,})?\.\w+$")
        for store in STORES:
            folder = os.path.join(store, os.path.dirname(rel))
            try:
                names = os.listdir(os.path.join(self.host.media_dir, folder))
            except OSError:
                continue
            for n in names:
                if name_re.match(n) and self.host.media.kind(n) == kind:
                    link = f"{folder}/{n}".replace(os.sep, "/").replace("//", "/")
                    out.append((link, os.path.join(self.host.media_dir, link)))
        return out

    def on_renamed(self, old_rel, new_rel):
        """! @brief file.renamed: a copy known by its name only is linked before the name is
        lost. (The event comes twice; the file can be written to once its row is there.)"""
        found = self._by_name(old_rel)
        if found and self.host.core.get_file_row(new_rel) is not None:
            self.link(new_rel, min(found, key=lambda f: os.path.getmtime(f[1]))[0])

    # -- finding ---------------------------------------------------------------------------
    def find(self, rel):
        """! @brief The kept originals of a file, the true one first.
        @return [{"id", "path", "name", "source", "ts", "size"}]; [] when nothing but the file
        itself is kept."""
        found = []
        raw = self.host.core.stored_raw(rel)
        if raw:                                   # a developed file can't be older than its raw
            found.append({"path": raw["path"], "name": raw["name"], "source": "raw", "ts": 0})
        link, fp = self._linked(rel)
        for ln, p in [(link, fp)] if fp else self._by_name(rel):
            store = next(s for s in STORES if ln.startswith(s + "/"))
            found.append({"path": p, "source": STORES[store], "ts": os.path.getmtime(p),
                          "name": re.sub(r"\.\d{9,}(?=\.\w+$)", "", os.path.basename(p))})
        for more in self.host.emit("file.originals", rel_path=rel):
            found += more or []
        out = {}
        for o in sorted(found, key=lambda o: o["ts"]):
            oid = hashlib.sha256(o["path"].encode("utf-8", "surrogatepass")).hexdigest()[:16]
            out.setdefault(oid, dict(o, id=oid, size=os.path.getsize(o["path"])))
        return list(out.values())

    # -- showing ---------------------------------------------------------------------------
    def view(self, path, name):
        """! @brief A kept file as the browser can show it: a still it can't decode (JXL,
        HEIC, a raw) as a JPEG, anything else as it is. `name` says what the bytes are (a
        revision's blob has no extension). @return a response."""
        media = self.host.media
        ext = os.path.splitext(name)[1].lower()
        mime = media.mime_for(name)
        if (media.input_kind(name) or media.kind(name)) != "image" or ext in media.SAFE_EXTS["image"]:
            resp = send_file(path, mimetype=mime or "application/octet-stream", conditional=True,
                             download_name=name)
            if not str(mime or "").startswith(("video/", "audio/")) and ext != ".pdf":
                # an uploaded SVG or HTML book must not run its scripts on this origin
                resp.headers["Content-Security-Policy"] = \
                    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
            resp.headers["X-Content-Type-Options"] = "nosniff"
            return resp
        core = self.host.core
        if media.is_raw(name):
            with tempfile.TemporaryDirectory(prefix="cim-original-") as tmp:
                png = os.path.join(tmp, "raw.png")
                img = core.read_image(png) if self.develop_raw(path, png) else None
        else:
            img = core.read_image(path)
        data = _jpeg(core.to_bgr(img)) if img is not None else None
        if data is None:
            return jsonify({"success": False, "error": core.t("encoding.originals.no_view", None)}), 415
        return send_file(io.BytesIO(data), mimetype="image/jpeg")


def _jpeg(bgr):
    """! @brief A BGR(A) or grey frame as JPEG bytes (OpenCV, else Pillow), or None."""
    if _HAVE_CV2:
        ok, buf = cv2.imencode(".jpg", bgr)
        return buf.tobytes() if ok else None
    if not _HAVE_PIL or bgr is None:
        return None
    try:
        rgb = bgr[..., 2::-1] if getattr(bgr, "ndim", 2) == 3 else bgr
        out = io.BytesIO()
        Image.fromarray(rgb).convert("RGB").save(out, "JPEG", quality=90)
        return out.getvalue()
    except Exception:
        return None


def _size(n):
    """! @brief Bytes as text."""
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n / 1024:.0f} KB"


def register(host, originals):
    """! @brief The routes, the "Original" strip among the file's actions and its window."""
    core = host.core

    def T(key, **params):
        """! @brief This window's text in the request's language."""
        return core.t("encoding.originals." + key, None, **params)

    def _arg(src):
        """! @brief The library file a request names, when the requester may see it, else None."""
        rel = str(src.get("filename") or "").replace("\\", "/").strip("/")
        fp = host.safe_path(host.media_dir, rel) if rel else None
        if not fp or any(p.startswith(".") for p in rel.split("/")) or not os.path.isfile(fp):
            return None
        return rel if host.check_path(rel) else None

    def _pick(src):
        """! @brief (path, name) of the kept original a request names by id, or None."""
        rel = _arg(src)
        o = next((o for o in (originals.find(rel) if rel else ()) if o["id"] == src.get("id")), None)
        return (o["path"], o["name"]) if o else None

    def _gone():
        return jsonify({"success": False, "error": core.t("errors.file_not_found", None)}), 404

    def api_list():
        """! @brief GET /api/originals?filename=: the kept originals of a file, the true one first."""
        rel = _arg(request.args)
        if rel is None:
            return _gone()
        return jsonify({"success": True, "originals": [
            {k: o[k] for k in ("id", "name", "source", "size")} for o in originals.find(rel)]})

    def api_view():
        """! @brief GET /api/originals/view?filename=&id=: a kept original, to look at."""
        got = _pick(request.args)
        return originals.view(*got) if got else _gone()

    def api_download():
        """! @brief POST /api/originals/download {filename, id}: a kept original's own bytes."""
        got = _pick(request.get_json(silent=True) or {})
        return send_file(got[0], as_attachment=True, download_name=got[1]) if got else _gone()

    def api_show():
        """! @brief POST /api/originals/show {filename, id}: a reply that shows a kept original
        in any front end: a picture in a window, anything else opened on its own."""
        d = request.get_json(silent=True) or {}
        got = _pick(d)
        if not got:
            return _gone()
        src = f"/api/originals/view?{urlencode({'filename': d['filename'], 'id': d['id']})}"
        if (host.media.input_kind(got[1]) or host.media.kind(got[1])) != "image":
            return jsonify({"success": True, "play": src, "name": got[1]})
        return jsonify({"success": True, "view": {"image": {"src": src, "alt": got[1], "size": 1600}}})

    def window():
        """! @brief The window: each kept original with View and Download."""
        rel = _arg(request.args)
        items = [{"title": o["name"], "badge": T("source." + o["source"]) if o["source"] in
                  ("raw", "reencoded", "upscaled") else o.get("label"),
                  "lines": [_size(o["size"])] + ([T("true_original")] if not i else []),
                  "actions": [ui.row_action(T("view"), url="/api/originals/show",
                                            body={"filename": rel, "id": o["id"]}),
                              ui.row_action(T("download"), url="/api/originals/download", variant="primary",
                                            body={"filename": rel, "id": o["id"]})]}
                 for i, o in enumerate(originals.find(rel) if rel else ())]
        return {"items": items} if items else {"lines": [T("none")]}

    def strip():
        """! @brief The button beside the file's other actions, while an original is kept."""
        rel = _arg(request.args)
        if rel is None or not originals.find(rel):
            return {"hidden": True}
        return {"actions": [ui.row_action(T("button"), open="originals", context={"filename": rel},
                                          title=T("button_tip"))]}

    host.add_route("/api/originals", api_list, feature=FEATURE)
    host.add_route("/api/originals/view", api_view, feature=FEATURE)
    host.add_route("/api/originals/download", api_download, methods=["POST"], feature=FEATURE)
    host.add_route("/api/originals/show", api_show, methods=["POST"], feature=FEATURE)
    host.add_panel("originals", T("title"), place="dialog", feature=FEATURE, blocks=[ui.status(window, id="kept")])
    host.add_panel("originals_strip", T("title"), place="area:editor_actions", feature=FEATURE,
                   blocks=[ui.status(strip, id="strip")])
    host.on("file.renamed", originals.on_renamed)