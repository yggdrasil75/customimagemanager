"""! @file
@brief Subtitle sidecars: file-name parsing ("Title.en.forced.srt"), finding a
video's subtitles among its folder's names, and SRT to WebVTT. Pure: no app
imports, no I/O.
"""
import re

## @brief Subtitle extensions.
SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".sub"}
## @brief Subtitle name flags that are not a language.
_FLAGS = ("forced", "sdh", "cc", "hi")


def _ext(name):
    """! @brief The lower-case extension of a file name ("" without one)."""
    i = name.rfind(".")
    return name[i:].lower() if i > 0 else ""


def _stem(name):
    """! @brief The file name without its extension."""
    i = name.rfind(".")
    return name[:i] if i > 0 else name


def parse_subtitle(name, stem):
    """! @brief A subtitle file of the video `stem`.
    "Title.en.srt", "Title.en.forced.srt", "Title.eng.sdh.srt", "Title.srt".
    @param name  a file name.
    @param stem  the video file's stem.
    @return {"file", "lang", "forced", "sdh"}, or None when `name` is not a subtitle of it."""
    if _ext(name) not in SUBTITLE_EXTS:
        return None
    rest = _stem(name)
    if rest.lower() != stem.lower() and not rest.lower().startswith(stem.lower() + "."):
        return None
    flags = [f.lower() for f in rest[len(stem):].split(".") if f]
    forced = "forced" in flags
    sdh = "sdh" in flags or "cc" in flags or "hi" in flags
    lang = next((f for f in flags if f not in _FLAGS), "")
    return {"file": name, "lang": lang, "forced": forced, "sdh": sdh}


def find_subtitles(names, stem):
    """! @brief The subtitles of the video `stem` among a folder's file names.
    @return [parse_subtitle record, ...] sorted by file name."""
    out = []
    for n in sorted(names):
        s = parse_subtitle(n, stem)
        if s:
            out.append(s)
    return out


def srt_to_vtt(text):
    """! @brief An SRT document as WebVTT (what a <track> element plays); a document
    that already is WebVTT comes back as it is."""
    body = (text or "").replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    if body.lstrip().startswith("WEBVTT"):
        return body
    out = []
    for block in re.split(r"\n{2,}", body.strip()):
        lines = block.split("\n")
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        if lines and "-->" in lines[0]:
            lines[0] = lines[0].replace(",", ".")
        out.append("\n".join(lines))
    return "WEBVTT\n\n" + "\n\n".join(out) + "\n"
