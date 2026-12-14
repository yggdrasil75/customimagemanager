"""! @file
@brief The description contract (metadata/description.py) for video files.

A video's description is kept in its XMP sidecar (dc:description): rewriting it into
the container would mean remuxing the whole file. The container's own tag (MP4 / MOV
desc and (c)cmt, Matroska DESCRIPTION / COMMENT, what yt-dlp and most taggers embed)
is adopted into the sidecar when the video is indexed, and read while the sidecar has
none.
"""
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

## @property _FFPROBE
# ffprobe on PATH, or None (then only the sidecar is read).
_FFPROBE = shutil.which("ffprobe")
## @property CONTAINER_KEYS
# Container tags holding a description, first found wins (ffprobe's lower-cased names).
CONTAINER_KEYS = ("description", "synopsis", "comment")


def container_description(path, timeout=15):
    """! @brief The description a video container carries, or ''.
    @param path     the video file.
    @param timeout  seconds ffprobe may take."""
    if not _FFPROBE or not path or not os.path.isfile(path):
        return ""
    try:
        p = subprocess.run([_FFPROBE, "-v", "error", "-print_format", "json",
                            "-show_entries", "format_tags", path],
                           capture_output=True, text=True, timeout=timeout)
        tags = (json.loads(p.stdout or "{}").get("format") or {}).get("tags") or {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""
    tags = {str(k).lower(): v for k, v in tags.items()}
    for k in CONTAINER_KEYS:
        v = str(tags.get(k) or "").strip()
        if v:
            return v
    return ""


def make(host):
    """! @brief The `description` object of the video_metadata service.
    @param host  the module host.
    @return SimpleNamespace(applies, read, write)."""

    def _api():
        """! @brief The metadata service's description dispatcher (looked up per call), or None."""
        svc = host.get_service("metadata")
        return getattr(svc, "description", None) if svc is not None else None

    def applies(rel):
        """! @brief True when this module is the description home of the file: a video."""
        return bool(rel) and bool(host.media.is_video(rel))

    def read(rel):
        """! @brief The sidecar's description, else the container's ('' when neither)."""
        api = _api()
        side = api.read_sidecar(rel) if api is not None else None
        if side is not None:
            return side
        ap = rel if os.path.isabs(str(rel)) else host.safe_path(host.media_dir, rel)
        return container_description(ap)

    def adopt(rel):
        """! @brief Copy the container's description into a sidecar that holds none yet
        (the sidecar is the one home from then on). @return True when one was adopted."""
        api = _api()
        if api is None or api.read_sidecar(rel) is not None:
            return False
        ap = rel if os.path.isabs(str(rel)) else host.safe_path(host.media_dir, rel)
        text = container_description(ap)
        return bool(text) and bool(api.write_sidecar(rel, text).get("success"))

    def write(rel, text):
        """! @brief Set ('' clears) the description in the XMP sidecar (created when needed).
        @return {"success", "changed", "error"?}."""
        api = _api()
        if api is None:
            return {"success": False, "changed": [],
                    "error": host.core.t("video_metadata.errors.no_sidecar_writer", None)}
        return api.write_sidecar(rel, text)

    return SimpleNamespace(applies=applies, read=read, write=write, adopt=adopt)
