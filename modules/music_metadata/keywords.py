"""! @file
@brief keywords.py - the keyword contract (SPEC_tagging section 1) for audio files.
==========================================
read(rel) -> {"tree", "has_tree", "keywords", "hierarchies"}: the mwg-kw tree and the
other hierarchies come from the file's XMP sidecar (the core metadata service's
keywords.read_sidecar); the flat keywords are the format's own keyword slot (ID3 TKWD,
Vorbis / ASF KEYWORDS, MP4 keyw) followed by the sidecar's dc:subject.
write(rel, tree=None, keywords=None, hierarchies=None): tree / hierarchies go to the
sidecar; keywords go to the keyword slot (through update_file and the "audio"
container) and to the sidecar's dc:subject.
Item-agnostic: values are kept verbatim; nothing here knows what a tag, a namespace
or a suggestion is.
"""
import os
from types import SimpleNamespace


def merge_keywords(*lists):
    """! @brief The lists joined, de-duplicated case-insensitively, order kept."""
    out, seen = [], set()
    for lst in lists:
        for k in lst or []:
            k = str(k)
            if k and k.lower() not in seen:
                seen.add(k.lower())
                out.append(k)
    return out


def _merge_results(results):
    """! @brief One {"success", "changed", "error"?} from several update results."""
    out = {"success": all(r.get("success") for r in results) if results else True,
           "changed": []}
    for r in results:
        for c in r.get("changed") or []:
            if c not in out["changed"]:
                out["changed"].append(c)
        if r.get("error") and "error" not in out:
            out["error"] = r["error"]
    return out


def make(host, tags, fire_written):
    """! @brief The `keywords` object of the music_metadata service.
    @param host          the module host.
    @param tags          the audio_tags module (format layer).
    @param fire_written  fn(rel, abs_path, fields, written): tells the on_written
                         listeners that `fields` ({"keywords": [...]}) went into the file.
    @return SimpleNamespace(applies, read, write)."""

    def _paths(p):
        """! @brief (rel, abs) for a rel or an absolute path (abs None when unsafe)."""
        p = str(p or "")
        if os.path.isabs(p):
            return host.core.rel(p), p
        rel = p.replace("\\", "/")
        return rel, host.safe_path(host.media_dir, rel)

    def _sidecar_api():
        """! @brief The core metadata service's keywords object, or None."""
        svc = host.get_service("metadata")
        return getattr(svc, "keywords", None) if svc is not None else None

    def applies(rel):
        """! @brief True for an audio file (by extension): this module is its keyword home."""
        return tags.is_audio(rel)

    def read(rel):
        """! @brief The file's keyword stores (see the file comment). Never raises."""
        rel, ap = _paths(rel)
        side = {}
        api = _sidecar_api()
        if api is not None and hasattr(api, "read_sidecar"):
            try:
                side = api.read_sidecar(rel) or {}
            except Exception as e:
                host.logger.warning(f"music_metadata: sidecar keywords of {rel}: {e}")
                side = {}
        native = tags.read_keywords(ap) if ap and os.path.exists(ap) else []
        return {"tree": list(side.get("tree") or []),
                "has_tree": bool(side.get("has_tree")),
                "keywords": merge_keywords(native, side.get("keywords")),
                "hierarchies": [list(h) for h in side.get("hierarchies") or []]}

    def _write_native(rel, ap, keywords):
        """! @brief The keyword slot through update_file (the "audio" container)."""
        patch = tags.keyword_patch(ap, keywords)
        if not patch:
            return {"success": False, "changed": [], "error": "not a tagged audio file"}
        try:
            res = host.update_file(rel, patch={"audio": patch})
        except ValueError as e:                               # no "audio" container writer
            return {"success": False, "changed": [], "error": str(e)}
        if res.get("success"):
            fire_written(rel, ap, {"keywords": tags.split_keywords(list(keywords))}, True)
        return res

    def write(rel, tree=None, keywords=None, hierarchies=None):
        """! @brief Replace the stores given (None leaves one untouched).
        @return {"success", "changed", "error"?} merged over every home written."""
        rel, ap = _paths(rel)
        if not ap or not os.path.exists(ap):
            return {"success": False, "changed": [], "error": "file not found"}
        results = []
        if keywords is not None:
            keywords = [str(k) for k in keywords]
            results.append(_write_native(rel, ap, keywords))
        if tree is not None or keywords is not None or hierarchies is not None:
            api = _sidecar_api()
            if api is None or not hasattr(api, "write_sidecar"):
                results.append({"success": False, "changed": [],
                                "error": "the metadata service has no keywords.write_sidecar"})
            else:
                try:
                    results.append(api.write_sidecar(rel, tree=tree, keywords=keywords,
                                                     hierarchies=hierarchies)
                                   or {"success": False, "changed": []})
                except Exception as e:
                    results.append({"success": False, "changed": [],
                                    "error": f"{type(e).__name__}: {e}"})
        return _merge_results(results)

    return SimpleNamespace(applies=applies, read=read, write=write)
