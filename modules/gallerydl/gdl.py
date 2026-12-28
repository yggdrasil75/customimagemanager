"""! @file
@brief gallery-dl integration - uses the gallery-dl *library* directly.

gallery-dl is a Python package, so we import it and drive its Job classes
in-process rather than shelling out to a `gallery-dl` binary and parsing stdout.
That means no dependency on a console script being on PATH (a `pip install
gallery-dl` gives you the importable module regardless), no subprocess, and no
JSON-over-stdout round-trip.

Two jobs, nothing more:

  discover_fields(url) -> {"site": str, "fields": [str, ...]}
        Runs a DataJob (no download) with resolve enabled so a booru search or
        user page descends into real per-post metadata, and returns the flat,
        sorted union of metadata keys plus the extractor category. This is what
        the settings UI shows the first time you add a site: pick which field
        feeds `tags` (and their namespace) vs `description`.

  download(url, dest) -> yields (media_path, metadata_dict)
        Runs a DownloadJob into `dest` with a JSON-metadata postprocessor, then
        yields each downloaded media file paired with its parsed sidecar. The
        caller maps that onto the upload's tags/description and hands the file
        to the normal ingest path.

Config isolation: gallery-dl's config is process-global module state. Before
each call we clear it and load nothing, so the user's own
~/.config/gallery-dl/config.json can't narrow the metadata we collect (a
`metadata.include`/`fields`/`exclude` there would silently trim fields and break
discovery). Anything a site genuinely needs to auth (API key, cookies) is passed
explicitly by the caller via `opts` - a list of "path.key=value" strings applied
for the duration of the call and then restored. Because that config is global, a
module lock serialises gdl calls so concurrent requests don't clobber each
other's settings.
"""
import json
import logging
import os
import threading

from optional_deps import optional_import
from common import wait_for_space
from modules.threading import thread_manager
# gallery-dl is optional; without it the Fetch feature is hidden (capabilities.py)
# and these stay None. Every entry point below guards on _HAVE_GDL.
_gconfig, _HAVE_GDL = optional_import("gallery_dl.config")
_gexc, _ = optional_import("gallery_dl.exception")
_gfind, _ = optional_import("gallery_dl.extractor", attr="find")
_gjob, _ = optional_import("gallery_dl.job")
DataJob = getattr(_gjob, "DataJob", None) if _gjob else None
DownloadJob = getattr(_gjob, "DownloadJob", None) if _gjob else None

_find_lock = threading.Lock()

def _find_extractor(url):
    if _gfind is None:
        return None
    with _find_lock:
        return _gfind(url)

_log = logging.getLogger("gdl")

# Media extensions gallery-dl may drop next to its .json sidecars. Anything not
# in here (its own .json, .txt notes) is ignored when pairing files to metadata.
_MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".webm", ".mp4", ".mkv", ".avif",
    ".jxl", ".bmp", ".tiff", ".tif", ".mov", ".m4v", ".apng", ".svg",
}

_config_lock = threading.RLock()
_site_locks = {}
_site_locks_guard = threading.Lock()

def _lock_for_site(site):
    """! @brief Return the (shared) lock for a site, creating it on first use."""
    key = site or ""
    with _site_locks_guard:
        lk = _site_locks.get(key)
        if lk is None:
            lk = _site_locks[key] = threading.RLock()
        return lk

# Kept for the discovery path (see discover_fields), which still needs config
# mutated and read within one short critical section.
_lock = _config_lock

class GdlError(RuntimeError):
    pass

def available():
    """! @brief True if the gallery-dl library is importable. This module now imports
    cleanly even when gallery-dl is absent (optional dep), so callers/UI must
    check this rather than assume presence."""
    return _HAVE_GDL

def check_cookies(text):
    """! @brief A pasted login's cookies as gallery-dl will read them.
    A cookies.txt export (tab-separated lines, or a "#" header) whose tabs were lost to
    spaces on the way (a text viewer, a chat, a terminal) is repaired: a line of seven
    whitespace-separated fields is joined with tabs again (the value keeps its spaces).
    A "name=value; ..." string is counted as gallery-dl's dict form takes it.
    @return (text to store, number of cookies, error or None): an error means gallery-dl
            would read no cookie from it, so it must not be saved as the login."""
    text = str(text or "")
    if not text.strip():
        return text, 0, None
    netscape = "\t" in text or text.lstrip().startswith("#")
    if not netscape:
        n = sum(1 for p in text.replace("\n", ";").split(";") if "=" in p and p.split("=", 1)[0].strip())
        return text, n, None if n else "no name=value pair in the cookies"
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "\t" not in s:
            parts = s.split(None, 6)
            if len(parts) == 7:
                line = "\t".join(parts)
        elif s.startswith("#HttpOnly_") and "\t" not in s:       # an http-only cookie's line
            parts = s.split(None, 6)
            if len(parts) == 7:
                line = "\t".join(parts)
        lines.append(line)
    fixed = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
    try:
        import io
        from gallery_dl import util as _gutil
        n = len(list(_gutil.cookiestxt_load(io.StringIO(fixed))))
    except Exception as e:
        return text, 0, "gallery-dl cannot read these cookies ({}): a cookies.txt line has seven " \
                        "tab-separated fields".format(e)
    return fixed, n, None if n else "no cookie lines in the cookies.txt"


def _opts_to_kvlist(opts):
    """! @brief Turn ["extractor.danbooru.username=me", ...] into the (path, key, value)
    tuples config.apply() wants. A bare "key=value" targets the ("extractor",)
    section; a dotted "a.b.key=value" nests under ("a","b")."""
    kvlist = []
    for item in opts or []:
        if not item or "=" not in item:
            continue
        dotted, value = item.split("=", 1)
        parts = dotted.split(".")
        key = parts[-1]
        path = tuple(parts[:-1]) or ("extractor",)
        # best-effort JSON coercion so "true"/"123"/'["a"]' aren't left as str
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            pass
        kvlist.append((path, key, value))
    return kvlist

def _fresh_config(opts):
    """! @brief Clear any loaded user config and return the scoped-options context
    manager to apply `opts` for the call. Caller uses it as a `with` block."""
    _gconfig.clear()
    return _gconfig.apply(_DEFAULT_INCLUDES + _opts_to_kvlist(opts))

# Ask extractors that gate extra metadata behind an "includes" list to hand it
# over - most importantly `notes` (translation/annotation boxes on e621,
# danbooru, gelbooru, ...), which is what the "regions" mapping target consumes.
# Without this the field never appears in discovery and is never populated at
# fetch, so a regions mapping would silently produce nothing. Set before user
# opts so a site that names a different include, or a user who wants to turn it
# off, can override it.
_DEFAULT_INCLUDES = [
    (("extractor",), "metadata", "notes,pools,tags"),
]

class _ErrorCapture(logging.Handler):
    """! @brief Grabs the first ERROR-level record an extractor logs. gallery-dl swallows
    extractor exceptions and only logs them, so this is how we recover a real
    message (e.g. reddit's authorization failure) to show the user."""
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.message = ""
    def emit(self, record):
        if not self.message:
            self.message = record.getMessage()

# gallery-dl exit codes are a bitmask; 16 is the "authorization/login required"
# bit. We also sniff the message text because not every auth failure sets it.
_AUTH_BIT = 16
_AUTH_HINTS = ("login", "log in", "auth", "unauthorized", "authorization",
               "credential", "cookie", "403", "forbidden", "account required")

def _looks_like_auth(x):
    if isinstance(x, int):
        return bool(x & _AUTH_BIT)
    s = str(x).lower()
    return any(h in s for h in _AUTH_HINTS)

def _flatten(obj, prefix=""):
    """! @brief Flatten nested dicts into dotted keys, so a booru's
    `{"tags": [...], "user": {"name": ...}}` surfaces both `tags` and
    `user.name` as selectable fields. Lists and scalars are leaves."""
    out = {}
    for k, v in obj.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out

def discover_fields(url, opts=None, resolve=2):
    """! @brief Return the metadata fields available for `url` as
    {"site": category, "fields": sorted([...])}.

    Uses a DataJob with `resolve` so a queue-style URL (search/user page)
    descends into actual per-post metadata instead of stopping at the parent -
    the fields returned are the real ones a download would expose. `opts` passes
    site credentials explicitly (see module docstring)."""
    if not _HAVE_GDL:
        raise GdlError("gallery-dl is not installed on this server")
    if not _find_extractor(url):
        raise GdlError(f"No gallery-dl extractor matches that URL: {url}")
    captured = _ErrorCapture()
    with _lock, _fresh_config(opts):
        job = DataJob(url, file=None, resolve=resolve)
        _log_obj = getattr(job.extractor.log, "logger", job.extractor.log)
        _log_obj.addHandler(captured)
        try:
            status = job.run()
        finally:
            _log_obj.removeHandler(captured)
        meta_dicts = list(job.data_meta)

    expected = site_of(url) or ""

    # A nonzero status means the extractor failed - treat any dicts it produced
    # as untrustworthy (they're the interstitial page) and surface the real
    # error instead of the CSS blob.
    if status:
        msg = captured.message or f"gallery-dl could not read that URL (status {status})."
        if _looks_like_auth(msg) or _looks_like_auth(status):
            msg = (msg + "  This site requires login - set an auth method below "
                   "and press Check fields again.").strip()
        raise GdlError(msg)

    fields, site = set(), ""
    for kw in meta_dicts:
        if not isinstance(kw, dict):
            continue
        cat = kw.get("category") or kw.get("subcategory") or ""
        if expected and cat and cat != expected:
            continue
        flat = _flatten(kw)
        fields.update(flat.keys())
        site = site or cat

    if not fields:
        hint = ("  This site may require login - set an auth method below and "
                "retry.") if expected else ""
        raise GdlError(f"gallery-dl found no metadata for that URL.{hint}")
    return {"site": site or expected, "fields": sorted(fields)}

def site_of(url, opts=None):
    """! @brief The extractor category for a URL (e.g. 'danbooru'), from the extractor
    class itself - no network needed."""
    extr = _find_extractor(url)
    return getattr(extr, "category", "") if extr else ""

def download(url, dest, opts=None, on_file=None):
    if not _HAVE_GDL:
        raise GdlError("gallery-dl is not installed on this server")
    os.makedirs(dest, exist_ok=True)
    if not _find_extractor(url):
        raise GdlError(f"No gallery-dl extractor matches that URL: {url}")

    # Force our output dir, a flat layout (no per-site subfolders), and a
    # full-metadata JSON sidecar per file.
    cat = site_of(url)
    scope = ("extractor", cat) if cat else ("extractor",)
    pin = [
        (scope, "base-directory", dest),
        (scope, "directory", []),
        (scope, "postprocessors",
         [{"name": "metadata", "mode": "json"}]),
    ]

    # Run the (synchronous, blocking) DownloadJob on a background thread and
    # watch `dest` for finished files from this one. gallery-dl writes each
    # media file and its .json sidecar as it goes, so a media file whose sidecar
    # already exists is complete and safe to hand off - no gallery-dl internals
    # or per-version hook APIs involved, just the filesystem it's producing.
    err_box = {}

    class _PausableJob(DownloadJob):
        ## @brief gallery-dl dispatches every file through handle_url; blocking here
        # pauses the download (not the job) until the disk has room again.
        def handle_url(self, url, kwdict):
            wait_for_space(dest)
            thread_manager.checkpoint()
            return super().handle_url(url, kwdict)

    def _run_job():
        try:
            job = _PausableJob(url)
            job.run()
        except Exception as e:                        # surfaced after join
            err_box["err"] = e

    site = site_of(url) or url
    def _scoped(kv):
        for path, key, value in kv:
            if cat and path == ("extractor",):
                path = ("extractor", cat)
            yield (path, key, value)
    kvlist = _DEFAULT_INCLUDES + pin + list(_scoped(_opts_to_kvlist(opts)))
    with _lock_for_site(site):
        with _config_lock:
            for path, key, value in kvlist:
                _gconfig.set(path, key, value)

        worker = thread_manager.helper("gallery-dl", _run_job)

        seen = set()
        # Poll while the job runs, yielding each file once its sidecar lands.
        while worker.is_alive():
            for mpath, meta in _ready_files(dest, seen):
                if on_file:
                    try:
                        on_file(mpath, meta)
                    except Exception as e:
                        _log.warning("gdl on_file failed for %s: %s", mpath, e)
                yield mpath, meta
            worker.join(timeout=0.5)
        # Final sweep: catch the last file(s) finished between polls, and any
        # media whose sidecar never appeared (fall back to the file itself).
        for mpath, meta in _ready_files(dest, seen, final=True):
            if on_file:
                try:
                    on_file(mpath, meta)
                except Exception as e:
                    _log.warning("gdl on_file failed for %s: %s", mpath, e)
            yield mpath, meta

    err = err_box.get("err")
    if not seen:
        raise GdlError(str(err) if err else "gallery-dl downloaded nothing.")

def _ready_files(dest, seen, final=False):
    """! @brief Yield (media_path, metadata) for media files in `dest` not yet in `seen`.
    Normally a file is 'ready' only once its .json sidecar exists (so we don't
    grab a half-written download); on the `final` sweep we take remaining media
    regardless, reading an empty sidecar if none was written."""
    for mpath in _pair_media(dest):
        if mpath in seen:
            continue
        has_side = os.path.exists(mpath + ".json")
        if has_side or final:
            seen.add(mpath)
            yield mpath, _read_sidecar(mpath)

def _pair_media(root):
    """! @brief All downloaded media files under root (recursive), excluding sidecars."""
    found = []
    for dirpath, _, names in os.walk(root):
        for n in names:
            ext = os.path.splitext(n)[1].lower()
            if ext in _MEDIA_EXTS:
                found.append(os.path.join(dirpath, n))
    return sorted(found)

def _read_sidecar(media_path):
    """! @brief gallery-dl writes `<media>.json` next to each file. Return it flattened,
    or {} if absent/unreadable - a missing sidecar shouldn't drop the image."""
    side = media_path + ".json"
    try:
        with open(side) as f:
            return _flatten(json.load(f))
    except (OSError, json.JSONDecodeError):
        return {}

def apply_mapping(meta, mapping):
    """! @brief Turn a gallery-dl metadata dict into the library's ingest packet using a
    saved per-site mapping of {source_field: target}.

    `target` is one of:
      "tags"        - source becomes tags (handed to the tagging module by the
                      upload; dropped while it is off). A list is used as-is; a
                      scalar is split on commas/whitespace. A value that starts
                      with a known namespace ("character:reimu") lands there, the
                      rest in general. Multiple sources mapped to "tags" are
                      concatenated (deduped, order preserved).
      "tags:<ns>"   - same as "tags", but every tag from this source goes to the
                      tagging namespace <ns>: "tags:character" turns
                      ["reimu","marisa"] into ["character:reimu","character:marisa"].
                      A trailing colon (the old prefix form "tags:character:") is
                      the same namespace. An <ns> the tagging module does not know
                      leaves "<ns>:<tag>" as a general tag. Dedup happens after
                      namespacing, so the same tag in two namespaces is kept.
      "description" - source is appended to the description (newline-joined when
                      several sources map here). Non-str is JSON-stringified.
      "regions"     - source is a list of booru "note" dicts
                      ({x,y,width,height,body}); each becomes a normalized region
                      box (cx/cy/w/h in 0..1 + the note text as its description).
                      Needs the post's own width/height to normalize; those are
                      read from meta ("width"/"height", or "image_width"/... ).
      "exif:<Tag>"  - source is written to the named EXIF tag (e.g.
                      "exif:Artist", "exif:ImageDescription"). Collected into an
                      "exif" patch dict {TagName: value} that the ingest side
                      hands to exif_export.write_exif(), which validates the tag,
                      coerces the type, and silently skips unknown/read-only
                      tags. This opens up ~all of the EXIF schema as targets.
      "xmp:<Token>" - source is written to the named XMP property (e.g.
                      "xmp:Xmp.dc.creator", "xmp:dc.rights"). Collected into an
                      "xmp" patch dict {token: value} handed to
                      xmp_export.write_xmp(), which validates against the schema,
                      coerces by type, and MERGES into the sidecar the core
                      write already produced. Opens up ~all of the XMP schema
                      (dc, iptcCore, iptcExt, cc, prism, ...) as targets.
                      (iptc: is reserved for when an IPTC writer exists.)
      anything else - passthrough: stored under that key in the packet verbatim,
                      so extra booru fields can ride along untouched.

    Every discovered field can therefore be routed somewhere (or left unmapped,
    which just skips it). Unknown/missing source fields are skipped, never fatal.
    """
    out = {"tags": [], "description": "", "regions": [], "exif": {}, "xmp": {}}
    descs = []
    for src, target in (mapping or {}).items():
        if not src or not target or target == "ignore" or src not in meta:
            continue
        val = meta[src]
        if target == "tags" or target.startswith("tags:"):
            # "tags" -> as the source wrote them; "tags:<ns>" -> that namespace's text form
            ns = tag_namespace(target)
            out["tags"] += [f"{ns}:{t}" if ns else t for t in _as_tags(val)]
        elif target == "description":
            descs.append(val if isinstance(val, str) else json.dumps(val,
                         ensure_ascii=False))
        elif target == "regions":
            out["regions"] += _notes_to_regions(val, meta)
        elif target.startswith("exif:"):
            tag = target[len("exif:"):]
            if tag:
                # write_exif wants scalars; join lists (booru tag lists) into a
                # space-separated string, leave scalars as-is for it to coerce.
                out["exif"][tag] = (" ".join(str(v) for v in val)
                                    if isinstance(val, list) else val)
        elif target.startswith("xmp:"):
            tok = target[len("xmp:"):]
            if tok:
                # write_xmp coerces per the property's type (list vs scalar vs
                # lang-alt), so pass the raw value through unchanged.
                out["xmp"][tok] = val
        else:
            out[target] = val if isinstance(val, str) else json.dumps(val,
                          ensure_ascii=False)

    # dedupe tags, preserve first-seen order
    seen, deduped = set(), []
    for t in out["tags"]:
        if t not in seen:
            seen.add(t); deduped.append(t)
    out["tags"] = deduped
    if descs:
        out["description"] = "\n".join(d for d in descs if d)
    # drop empty structural keys so they don't override existing file metadata
    if not out["regions"]:
        out.pop("regions")
    if not out["exif"]:
        out.pop("exif")
    if not out["xmp"]:
        out.pop("xmp")
    return out

def tag_namespace(target):
    """! @brief The tagging namespace of a "tags:<ns>" mapping target ("" for plain "tags").
    The old prefix form "tags:character:" names the same namespace."""
    if not str(target or "").startswith("tags:"):
        return ""
    return target[len("tags:"):].strip().rstrip(":").strip()

def _as_tags(val):
    """! @brief A source value -> list of tag strings."""
    if isinstance(val, list):
        return [str(t).strip() for t in val if str(t).strip()]
    return [t for t in str(val).replace(",", " ").split() if t]

def _notes_to_regions(notes, meta):
    """! @brief Convert a list of booru note/translation dicts into region boxes.

    Booru notes give pixel coords {x, y, width, height, body} against the full
    image; the app's regions are normalized center-form (cx, cy, w, h in 0..1)
    with a text description. We normalize using the post's own pixel dimensions
    (several key spellings seen across sites). Notes without usable geometry are
    skipped rather than emitted at bad coordinates.
    """
    if not isinstance(notes, list):
        return []
    iw = _first_num(meta, ("width", "image_width", "file.width", "file_width"))
    ih = _first_num(meta, ("height", "image_height", "file.height", "file_height"))
    if not iw or not ih:
        return []  # can't place boxes without image dimensions
    regions = []
    for n in notes:
        if not isinstance(n, dict):
            continue
        x = _num(n.get("x")); y = _num(n.get("y"))
        w = _num(n.get("width")); h = _num(n.get("height"))
        if None in (x, y, w, h) or w <= 0 or h <= 0:
            continue
        body = n.get("body") or n.get("text") or ""
        regions.append({
            "cx": max(0.0, min(1.0, (x + w / 2) / iw)),
            "cy": max(0.0, min(1.0, (y + h / 2) / ih)),
            "w":  max(0.0, min(1.0, w / iw)),
            "h":  max(0.0, min(1.0, h / ih)),
            "class_name": "translation",
            "region_name": (str(body)[:60] or "note"),
            "region_desc": str(body),
            "confirmed": True,
        })
    return regions

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _first_num(meta, keys):
    for k in keys:
        if k in meta:
            n = _num(meta[k])
            if n:
                return n
    return None

if __name__ == "__main__":
    # Self-check: pure-logic parts run offline (no network, no live extractor).
    assert _flatten({"a": 1, "b": {"c": 2, "d": {"e": 3}}}) == \
        {"a": 1, "b.c": 2, "b.d.e": 3}, "flatten nested failed"

    m = {"tag_string": "1girl solo blue_sky", "rating": "s",
         "note": {"body": "hi"}}
    fm = _flatten(m)
    assert fm["note.body"] == "hi"
    mapped = apply_mapping(fm, {"tag_string": "tags", "rating": "description"})
    assert mapped["tags"] == ["1girl", "solo", "blue_sky"], mapped
    assert mapped["description"] == "s", mapped

    assert apply_mapping({"tags": ["a", "b"]}, {"tags": "tags"})["tags"] == ["a", "b"]
    assert apply_mapping({}, {"nope": "tags"})["tags"] == []
    assert apply_mapping({"x": "1"}, {"x": "ignore"}) == {"tags": [], "description": ""}

    # multiple sources -> tags: concatenated + deduped, order preserved
    multi = apply_mapping(
        {"a": "1girl solo", "b": ["solo", "sky"]},
        {"a": "tags", "b": "tags"})
    assert multi["tags"] == ["1girl", "solo", "sky"], multi

    # tags:<ns> puts each tag in a namespace (old "tags:<ns>:" alike); same tag in
    # different namespaces kept
    pfx = apply_mapping(
        {"chars": ["reimu", "marisa"], "artist": "zun", "general": ["solo"]},
        {"chars": "tags:character:", "artist": "tags:artist", "general": "tags"})
    assert "character:reimu" in pfx["tags"] and "character:marisa" in pfx["tags"], pfx
    assert "artist:zun" in pfx["tags"] and "solo" in pfx["tags"], pfx
    assert tag_namespace("tags") == "" and tag_namespace("tags:meta:") == "meta"
    # a bare tag and the same value namespaced coexist (dedup is post-namespace)
    coex = apply_mapping({"a": ["x"], "b": ["x"]},
                         {"a": "tags", "b": "tags:copyright"})
    assert coex["tags"] == ["x", "copyright:x"], coex

    # multiple sources -> description: newline-joined
    dd = apply_mapping({"c": "char note", "d": "artist note"},
                       {"c": "description", "d": "description"})
    assert dd["description"] == "char note\nartist note", dd

    # passthrough target keeps arbitrary fields
    pt = apply_mapping({"src": "http://x/y"}, {"src": "source_url"})
    assert pt["source_url"] == "http://x/y", pt

    # exif: target collects into an exif patch; list source is space-joined
    ex = apply_mapping({"author": "bob", "chars": ["a", "b"]},
                       {"author": "exif:Artist", "chars": "exif:XPKeywords"})
    assert ex["exif"] == {"Artist": "bob", "XPKeywords": "a b"}, ex
    # no exif mappings -> no exif key
    assert "exif" not in apply_mapping({"a": "1"}, {"a": "tags"})

    # xmp: target collects into an xmp patch, raw value preserved for write_xmp
    xm = apply_mapping({"artist": "bob", "chars": ["a", "b"]},
                       {"artist": "xmp:Xmp.dc.creator", "chars": "xmp:dc.subject"})
    assert xm["xmp"] == {"Xmp.dc.creator": "bob", "dc.subject": ["a", "b"]}, xm
    assert "xmp" not in apply_mapping({"a": "1"}, {"a": "tags"})

    # notes -> regions: e621-style {x,y,width,height,body} normalized to cx/cy/w/h
    notes_meta = {
        "width": 100, "height": 200,
        "notes": [{"x": 10, "y": 20, "width": 30, "height": 40, "body": "hi"},
                  {"x": 0, "y": 0, "width": 0, "height": 5}],  # bad geom -> skip
    }
    rr = apply_mapping(notes_meta, {"notes": "regions"})
    assert len(rr["regions"]) == 1, rr
    r = rr["regions"][0]
    assert abs(r["cx"] - 0.25) < 1e-9 and abs(r["cy"] - 0.20) < 1e-9, r
    assert abs(r["w"] - 0.30) < 1e-9 and abs(r["h"] - 0.20) < 1e-9, r
    assert r["region_desc"] == "hi" and r["class_name"] == "translation", r
    # no dimensions -> no regions, and empty regions key is dropped
    assert "regions" not in apply_mapping({"notes": [{"x":1,"y":1,"width":1,"height":1}]},
                                          {"notes": "regions"})

    kv = _opts_to_kvlist(["extractor.danbooru.username=me", "bad", "n=5",
                          "flag=true"])
    assert (("extractor", "danbooru"), "username", "me") in kv, kv
    assert (("extractor",), "n", 5) in kv, kv          # JSON-coerced int
    assert (("extractor",), "flag", True) in kv, kv    # JSON-coerced bool
    assert all("bad" not in str(t) for t in kv), kv    # no '=' -> dropped
    print("gdl self-check OK")