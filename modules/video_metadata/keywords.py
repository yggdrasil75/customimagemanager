"""! @file
@brief The keyword contract (SPEC_tagging.md section 1) for video files.
A video carries its keywords in its XMP sidecar only (no .nfo is written for
them), so read / write hand over to the core metadata module's sidecar
implementation. Item-agnostic: values go through verbatim, nothing here knows
what a tag, a namespace or a suggestion is.
"""
from types import SimpleNamespace


def _empty():
    """! @brief A read result for a file without any keyword data."""
    return {"tree": [], "has_tree": False, "keywords": [], "hierarchies": []}


def make(host):
    """! @brief The `keywords` object of the video_metadata service.
    @param host  the module host.
    @return SimpleNamespace(applies, read, write)."""

    def _sidecar():
        """! @brief The core metadata module's keyword object (looked up per call), or None."""
        svc = host.get_service("metadata")
        return getattr(svc, "keywords", None) if svc is not None else None

    def applies(rel):
        """! @brief True when this module is the keyword home of the file: a video.
        @param rel  a library-relative or absolute path."""
        return bool(rel) and bool(host.media.is_video(rel))

    def read(rel):
        """! @brief The file's keyword data from its XMP sidecar.
        @return {"tree", "has_tree", "keywords", "hierarchies"} (the contract shapes)."""
        kw = _sidecar()
        if kw is None:
            return _empty()
        out = kw.read_sidecar(rel)
        return out if out is not None else _empty()

    def write(rel, tree=None, keywords=None, hierarchies=None):
        """! @brief Replace the given keyword stores in the file's XMP sidecar (created
        when needed); None leaves a store untouched.
        @return {"success", "changed", "error"?}."""
        if tree is None and keywords is None and hierarchies is None:
            return {"success": True, "changed": False}
        kw = _sidecar()
        if kw is None:
            return {"success": False, "changed": False,
                    "error": host.core.t("video_metadata.errors.no_sidecar_writer", None)}
        return kw.write_sidecar(rel, tree=tree, keywords=keywords, hierarchies=hierarchies)

    return SimpleNamespace(applies=applies, read=read, write=write)
