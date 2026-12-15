"""! @file
@brief Video metadata module - format-level helpers for video files, shared by the
movies and tv modules through the `video_metadata` service, and the description
home of videos.
======================================================================
This module owns, layout-agnostic (which folder an .nfo or poster belongs to
stays in movies / tv):
  - Kodi / Plex .nfo reading and writing (nfo.py);
  - artwork download beside a video (images.py);
  - subtitle sidecar names, finding a video's subtitles, SRT to WebVTT (subtitles.py);
  - `description`: the description home of every video: the XMP sidecar's
    dc:description, read from the container's own tag while the sidecar has none
    (description.py).

Service `host.get_service("video_metadata")` (a SimpleNamespace):
    parse_nfo(text, roots=("movie", "tvshow", "episodedetails")) -> dict
    build_nfo(root, fields) -> str   ("movie" | "tvshow" | "episodedetails"; the
                                      metasrc movie / tv field names)
    download_image(url, dest_path) -> bool   (atomic; only image bytes are kept)
    looks_like_image(first_bytes) -> bool    MAX_IMAGE_BYTES  the largest picture kept
    parse_subtitle(name, stem) -> {"file", "lang", "forced", "sdh"} | None
    find_subtitles(names, stem) -> [parse_subtitle record, ...]
    srt_to_vtt(text) -> str
    SUBTITLE_EXTS  set of subtitle extensions
    description.applies(rel) / .read(rel) / .write(rel, text)
"""
from types import SimpleNamespace

from . import description, images, nfo, subtitles

MANIFEST = {
    "id":          "video_metadata",
    "name":        "Video metadata",
    "version":     "1.0.1",
    "description": "Video metadata: .nfo files (read and write), artwork downloads, subtitles and descriptions of video files.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "assets":      [],
}


def make_service(host):
    """! @brief The `video_metadata` service object.
    @param host  the module host (the description part looks services and media up on it)."""
    return SimpleNamespace(
        parse_nfo=nfo.parse_nfo,
        build_nfo=nfo.build_nfo,
        download_image=images.download_image,
        looks_like_image=images.looks_like_image,
        MAX_IMAGE_BYTES=images.MAX_BYTES,
        parse_subtitle=subtitles.parse_subtitle,
        find_subtitles=subtitles.find_subtitles,
        srt_to_vtt=subtitles.srt_to_vtt,
        SUBTITLE_EXTS=frozenset(subtitles.SUBTITLE_EXTS),
        description=description.make(host),
    )


def register(host):
    """! @brief Publish the `video_metadata` service."""
    host.provide_service("video_metadata", make_service(host))
    host.logger.info("video_metadata module: video_metadata service registered")
