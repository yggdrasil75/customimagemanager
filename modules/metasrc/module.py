"""! @file
@brief Metadata sources hub - registry + search/apply for external lookups.
======================================================================
Plex has its own library and falls back to IMDb/TVDB; Calibre asks
Goodreads/Google. This module is that fallback layer for the three media
kinds the app manages: photos, music and books. It owns the registry, the
HTTP helper, the "what do I know about this file" query builder, the
candidate merge and the per-kind writer. It knows nothing about any
particular site: every site is its own module (metasrc_openlibrary,
metasrc_musicbrainz, metasrc_danbooru, ...) that registers into the
`metasrc` service this module publishes.

A source is a dict:
    id          stable id ("openlibrary")
    label       human label
    kind        "photo" | "music" | "book" | "movie" | "tv"
    priority    optional int; higher sorts first in the candidate list
    available() -> bool             (optional; key configured, etc.)
    search(query) -> [candidate]    query: {"q", "rel_path", "abs_path",
                                    "current": <current fields>, plus kind
                                    hints: isbn/title/authors, artist/album,
                                    md5/lat/lon}. isbn is digits only, "" when
                                    the user searched for something else
    detail(id) -> fields            (optional; called on apply so search
                                    can stay one cheap request)

A candidate is {"id", "title", "subtitle", "thumb", "fields"}; the hub adds
"source". Fields are the kind's normalised keys:
    photo  tags, description, artist, source_url, and the place fields
           city, state, country, country_code, location (written to
           photoshop:City / State / Country, Iptc4xmpCore:CountryCode /
           Location - the homes the map module fills - never as tags)
    music  title, artist, album, albumartist, track, disc, year, genre (several
           separated by "; ", each its own tag value in the file), composer, tags
    book   title, authors[], series, series_index, publisher, published,
           language, isbn, description, subjects[], identifiers{}, cover (an image URL:
           applied, the picture is downloaded and put into the book)
    movie  title, originaltitle, year, plot, tagline, genres[], runtime, rating,
           mpaa, premiered, studios[], directors[], writers[], countries[],
           actors[{name, role, order, thumb}], ids{imdb, tmdb, tvdb, wikidata},
           poster, fanart (image URLs), tags
    tv     the show: title, originaltitle, year, plot, genres[], premiered, status,
           studios[], actors[...], ids{...}, poster, fanart; one episode (query
           season / episode given): season, episode, episode_title, aired,
           episode_plot, directors[], writers[], guests[...], thumb

The movie and tv kinds belong to the modules that own those libraries: they register
how to read a file's current fields, build its query and write the result with
`register_kind(kind, current=fn(rel), query=fn(rel, q, base) -> dict,
write=fn(rel, fields) -> (ok, error))`. A kind without a handler is searchable from an
import pipeline (Registry.best) but its /api/metasrc/apply answers "module is off".

Tags (any kind) are handed to the tagging module, never written here: `tags` is
either a list of tag texts (general, unless a text starts with a namespace tagging
knows, "character:x") or {namespace: [text, ...]} when the source knows what kind of
tag each is (booru categories {"character": [...], "copyright": [...], "general":
[...]}, a music service's genres {"genre": [...]}). Applying a lookup adds them
(confirmed, a union: a lookup never drops tags) through the `tagging` feature as the
requester; an import pipeline hands them to the `tagging` service with
`Registry.apply_tags`. While tagging is off they are skipped.
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from flask import request, jsonify

from modules import ui_kit as ui

from optional_deps import optional_import

pyexiv2, _HAVE_EXIV = optional_import("pyexiv2", quiet=True)

MANIFEST = {
    "id":          "metasrc",
    "name":        "Metadata sources",
    "version":     "1.2.0",
    "description": "Look up photo / music / book metadata from external sources "
                   "(Open Library, MusicBrainz, Danbooru, ...). Source modules "
                   "register into this one.",
    "core":        False,
    "requires":    [],
    "after":       ["books", "map", "tagging"],
    "pip":         [],
    "assets":      ["metasrc.js"],
}

KINDS = ("photo", "music", "book", "movie", "tv")
USER_AGENT = "customimagemanager/1.0 (+https://github.com/yggdrasil75/customimagemanager)"
_MUSIC_KEYS = ("title", "artist", "album", "albumartist", "track", "disc", "year", "genre", "composer")
_BOOK_KEYS = ("title", "authors", "series", "series_index", "publisher", "published",
              "language", "isbn", "description", "subjects", "identifiers")
## @brief Photo place fields -> (XMP token written, XMP keys read, IPTC IIM key read).
# Iptc4xmpCore is read under both prefixes exiv2 may report it with.
PLACE_FIELDS = {
    "city":         ("photoshop.City", ("Xmp.photoshop.City",), "Iptc.Application2.City"),
    "state":        ("photoshop.State", ("Xmp.photoshop.State",), "Iptc.Application2.ProvinceState"),
    "country":      ("photoshop.Country", ("Xmp.photoshop.Country",), "Iptc.Application2.CountryName"),
    "country_code": ("iptcCore.CountryCode", ("Xmp.iptcCore.CountryCode", "Xmp.iptc.CountryCode"),
                     "Iptc.Application2.CountryCode"),
    "location":     ("iptcCore.Location", ("Xmp.iptcCore.Location", "Xmp.iptc.Location"),
                     "Iptc.Application2.SubLocation"),
}


def http_json(url, params=None, headers=None, timeout=12, data=None, method=None):
    """! @brief GET (or POST `data`) `url` and parse JSON. Raises on HTTP/network error."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    hdrs.update(headers or {})
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "null")


## @property MAX_IMAGE
# The largest picture http_image takes, in bytes.
MAX_IMAGE = 20 * 1024 * 1024


def http_image(url, timeout=30):
    """! @brief Download a picture.
    @return its bytes. @throws ValueError or OSError."""
    if not str(url).lower().startswith(("http://", "https://")):
        raise ValueError("not a web address")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(MAX_IMAGE + 1)
    if not data or len(data) > MAX_IMAGE:
        raise ValueError("empty or too large")
    return data


def as_isbn(text):
    """! @brief The digits of an ISBN-10 or ISBN-13 typed with any spaces, dashes or prefix.
    @return "" when the text is not one."""
    s = re.sub(r"^\s*(?:urn:)?isbn(?:-1[03])?\s*:?", "", str(text or ""), flags=re.I)
    s = re.sub(r"[\s\u2010-\u2015-]", "", s).upper()
    return s if re.fullmatch(r"[0-9]{9}[0-9X]|97[89][0-9]{10}", s) else ""


def http_multipart(url, fields, files, headers=None, timeout=30):
    """! @brief POST multipart/form-data; files = {name: (filename, bytes)}."""
    b = "----cim" + hashlib.md5(os.urandom(8)).hexdigest()
    body = bytearray()
    for k, v in (fields or {}).items():
        body += (f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    for k, (fn, blob) in (files or {}).items():
        body += (f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{fn}\"\r\n"
                 "Content-Type: application/octet-stream\r\n\r\n").encode() + blob + b"\r\n"
    body += f"--{b}--\r\n".encode()
    hdrs = {"User-Agent": USER_AGENT, "Content-Type": f"multipart/form-data; boundary={b}"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=bytes(body), headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "null")


def _md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()



## @brief host.get_service, set at register: files are read through the
# metadata module's "exiv2" service (survives malformed XMP), else pyexiv2 directly.
_get_service = None


def _exiv2(path):
    """! @brief `with _exiv2(p) as img:` - a pyexiv2.Image to read from."""
    svc = _get_service("exiv2") if _get_service else None
    return svc["open"](path) if svc else pyexiv2.Image(path)

def _first_text(v):
    """! @brief A metadata value (list, lang-alt or text) as one stripped string."""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    if isinstance(v, dict):  # lang-alt
        v = next(iter(v.values()), "")
    return str(v or "").strip()


def file_places(path):
    """! @brief The place fields a photo already carries (sidecar XMP, then embedded XMP / IPTC).
    @return {city, state, country, country_code, location}: '' where the file has none.
    """
    out = {k: "" for k in PLACE_FIELDS}
    if not _HAVE_EXIV or not path:
        return out
    side = os.path.splitext(path)[0] + ".xmp"
    for p in ([side] if side != path and os.path.exists(side) else []) + \
             ([path] if os.path.exists(path) else []):
        try:
            with _exiv2(p) as img:
                xmp = img.read_xmp() or {}
                try:
                    iptc = {} if p == side else (img.read_iptc() or {})
                except Exception:
                    iptc = {}
        except Exception:
            continue
        for key, (_tok, xkeys, ikey) in PLACE_FIELDS.items():
            if out[key]:
                continue
            for xk in xkeys:
                out[key] = _first_text(xmp.get(xk))
                if out[key]:
                    break
            if not out[key]:
                out[key] = _first_text(iptc.get(ikey))
    return out


def place_patch(fields):
    """! @brief The XMP patch for the place fields among `fields` (country codes upper-cased)."""
    out = {}
    for key, (tok, _x, _i) in PLACE_FIELDS.items():
        v = str(fields.get(key) or "").strip()
        if v:
            out[tok] = v.upper() if key == "country_code" else v
    return out


def merge_fields(kind, current, fields, overwrite):
    """! @brief Fields to actually write: with overwrite=False only fill blanks. Tags are
    always passed on (tagging adds them: a lookup never drops yours)."""
    out = {}
    for k, v in (fields or {}).items():
        if v in (None, "", [], {}):
            continue
        cur = (current or {}).get(k)
        if k == "identifiers" and cur:
            both = {**cur, **v} if overwrite else {**v, **cur}
            if both != cur:
                out[k] = both
        elif k == "tags" or overwrite or cur in (None, "", [], {}, 0):
            out[k] = v
    return out


def tag_groups(tags):
    """! @brief A candidate's `tags` (see the file comment) as [(namespace or None, [text])]:
    a list is one group without a namespace (tagging's default, general), a dict one
    group per namespace. Empty texts and empty groups are dropped."""
    if not tags:
        return []
    items = tags.items() if isinstance(tags, dict) else [(None, tags)]
    out = []
    for ns, names in items:
        if isinstance(names, str):
            names = [names]
        names = [str(t).strip() for t in names or () if str(t or "").strip()]
        if names:
            out.append(((str(ns).strip() or None) if ns is not None else None, names))
    return out


def union_tags(a, b):
    """! @brief Two `tags` values (list or {ns: [text]}) joined, order kept, no repeats."""
    def _join(x, y):
        x = list(x or [])
        return x + [t for t in (y or []) if t not in x]
    if isinstance(a, dict) or isinstance(b, dict):
        out = {}
        for ns, names in tag_groups(a) + tag_groups(b):
            key = ns or "general"
            out[key] = _join(out.get(key), names)
        return out
    return _join(a, b)


def apply_tags(tagger, rel, tags, confirmed=True):
    """! @brief Hand a candidate's `tags` to the tagging module: one add per namespace.
    @param tagger     host.feature_api("tagging") (a user's apply) or
                      host.get_service("tagging") (an import pipeline); None: skipped.
    @param confirmed  False adds them as suggestions.
    @return None when nothing was handed over (no tagger, no tags), else
            {"success", "tags": [tag texts added], "error"?}."""
    groups = tag_groups(tags)
    if tagger is None or not groups:
        return None
    out = {"success": True, "tags": []}
    for ns, names in groups:
        res = tagger.add(rel, names, ns=ns, confirmed=confirmed) or {}
        if res.get("success"):
            out["tags"] += [t if ns is None else f"{ns}:{t}" for t in names]
        else:
            out["success"] = False
            out.setdefault("error", res.get("error") or "tagging failed")
    return out


class Registry:
    def __init__(self):
        self._sources = {}
        self._kinds = {}
        self._covers = deque(maxlen=2000)
        self.http_json = http_json
        self.http_image = http_image
        self.http_multipart = http_multipart

    def register(self, source):
        assert source["kind"] in KINDS, f"metasrc: bad kind {source.get('kind')!r}"
        self._sources[source["id"]] = source
        return source["id"]

    def get(self, sid):
        return self._sources.get(sid)

    def register_kind(self, kind, current=None, query=None, write=None):
        """! @brief The owner of a kind (movies, tv) says how to read a file's current
        fields, build its query and write a result (see the file comment)."""
        assert kind in KINDS, f"metasrc: bad kind {kind!r}"
        self._kinds[kind] = {"current": current, "query": query, "write": write}

    def kind_handler(self, kind):
        """! @brief The handler register_kind left for a kind, or {}."""
        return self._kinds.get(kind) or {}

    def for_kind(self, kind):
        return sorted((s for s in self._sources.values() if s["kind"] == kind),
                      key=lambda s: -(s.get("priority") or 0))

    def offer_cover(self, url):
        """! @brief Remember a cover address that a source answered with."""
        if url and url not in self._covers:
            self._covers.append(url)

    def cover_offered(self, url):
        """! @brief True for an address a source named: the server fetches no other."""
        return url in self._covers

    def available(self, source):
        try:
            return bool(source["available"]()) if callable(source.get("available")) else True
        except Exception:
            return False

    def with_detail(self, source, cand_id, fields):
        """! @brief A candidate's fields plus its source's detail(id) (lists unioned)."""
        fields = dict(fields or {})
        if source and callable(source.get("detail")) and cand_id is not None:
            for k, v in (source["detail"](cand_id) or {}).items():
                if v in (None, "", [], {}):
                    continue
                if k == "tags" and fields.get(k):
                    fields[k] = union_tags(fields[k], v)
                elif isinstance(v, list) and isinstance(fields.get(k), list):
                    fields[k] = fields[k] + [x for x in v if x not in fields[k]]
                else:
                    fields[k] = v
        return fields

    def best(self, kind, query, accept=None, per_source=5, log=None):
        """! @brief The first candidate `accept(query, fields)` takes, asking the sources of
        a kind in priority order (no request needed: an import pipeline's lookup).
        @return (source id, fields with detail) or (None, {})."""
        for s in self.for_kind(kind):
            if not self.available(s):
                continue
            try:
                cands = s["search"](dict(query)) or []
            except Exception as e:
                if log:
                    log(f"metasrc {s['id']}: {e}")
                continue
            for c in cands[:per_source]:
                fields = dict(c.get("fields") or {})
                if accept is not None and not accept(query, fields):
                    continue
                try:
                    fields = self.with_detail(s, c.get("id"), fields)
                except Exception as e:
                    if log:
                        log(f"metasrc detail {s['id']}: {e}")
                return s["id"], fields
        return None, {}

    def apply_tags(self, tagger, rel, tags, confirmed=True):
        """! @brief The module's apply_tags (for source and import modules on the service)."""
        return apply_tags(tagger, rel, tags, confirmed)

    def listing(self):
        return {k: [{"id": s["id"], "label": s["label"], "available": self.available(s)}
                    for s in self.for_kind(k)] for k in KINDS}


def register(host):
    global _get_service
    _get_service = host.get_service
    reg = Registry()
    host.provide_service("metasrc", reg)
    host.add_asset("metasrc.js")
    host.register_feature("metasrc", "Metadata lookup (read=search, write=apply)",
                          section="modules", default="write", role_defaults={"viewer": "read"})
    core = host.core
    log = host.logger

    ## @brief -- what we already know about the file (query hints + fill baseline) --
    def _current(kind, rel):
        own = reg.kind_handler(kind)
        if callable(own.get("current")):
            return own["current"](rel) or {}
        if kind in ("movie", "tv") or (kind == "music" and not host.has_service("music")) \
                or (kind == "book" and not host.has_service("books")):
            return {}
        if kind == "music":
            r = host.db().execute("SELECT * FROM music WHERE rel_path=?", (rel,)).fetchone()
            return {k: r[k] for k in _MUSIC_KEYS} if r else {}
        if kind == "book":
            r = host.db().execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone()
            if not r:
                return {}
            cur = {k: r[k] for k in _BOOK_KEYS}
            for k in ("authors", "subjects", "identifiers"):
                cur[k] = json.loads(r[k] or ("{}" if k == "identifiers" else "[]"))
            cur["cover"] = {"none": ""}.get(host.get_service("books")["cover_state"](rel), "own")
            return cur
        fp = host.safe_path(host.media_dir, rel)
        m = core.read_metadata(fp)
        return {"description": host.get_service("metadata").description.read(rel),
                "artist": m.get("artist") or "", **file_places(fp)}

    def _query(kind, rel, q):
        ap = host.safe_path(host.media_dir, rel) if rel else None
        cur = _current(kind, rel) if rel else {}
        query = {"rel_path": rel, "abs_path": ap, "current": cur, "q": (q or "").strip()}
        stem = os.path.splitext(os.path.basename(rel or ""))[0]
        own = reg.kind_handler(kind)
        if callable(own.get("query")):
            query.update(own["query"](rel, q, dict(query)) or {})
            query["q"] = query.get("q") or stem
        elif kind in ("movie", "tv"):
            query.update(title=stem)
            query["q"] = query["q"] or stem
        elif kind == "music":
            query.update(title=cur.get("title") or stem, artist=cur.get("artist") or "",
                         album=cur.get("album") or "")
            query["q"] = query["q"] or " ".join(x for x in (query["artist"], query["title"]) if x)
        elif kind == "book":
            query.update(title=cur.get("title") or stem, authors=cur.get("authors") or [],
                         isbn=as_isbn(query["q"] or cur.get("isbn")))
            query["q"] = query["q"] or " ".join([query["title"]] + query["authors"][:1])
        else:
            gps = None
            geo = host.get_service("geo")  # the map module: sidecar, embedded XMP, video tags
            if geo is not None and rel:
                try:
                    gps = geo["refresh"](rel)
                except Exception as e:
                    log.warning(f"metasrc: geo lookup {rel}: {e}")
            xmp_svc = host.get_service("xmp")
            if gps is None and ap and os.path.exists(ap) and xmp_svc:
                gps = xmp_svc["read_gps"](ap)   # sidecar, EXIF, embedded XMP
            query.update(md5=_md5(ap) if ap and os.path.exists(ap) else "",
                         lat=gps[0] if gps else None, lon=gps[1] if gps else None)
            query["q"] = query["q"] or stem
        return query

    # -- writers -----------------------------------------------------------
    def _write(kind, rel, fields):
        # One write path for every kind: core.update_file hands music / book
        # fields to the writer their module registered for that media kind.
        own = reg.kind_handler(kind)
        if kind in ("movie", "tv"):
            if not callable(own.get("write")):
                return False, f"{kind} module is off"
            return own["write"](rel, fields)
        if kind == "music":
            if not host.has_service("music"):
                return False, "music module is off"
            res = core.update_file(rel, set={k: v for k, v in fields.items() if k in _MUSIC_KEYS})
            return res.get("success", False), res.get("error", "")
        if kind == "book":
            if not host.has_service("books"):
                return False, "books module is off"
            res = core.update_file(rel, set={k: v for k, v in fields.items() if k in _BOOK_KEYS})
            return res.get("success", False), res.get("error", "")
        xmp = {k: v for k, v in (("dc.creator", [fields["artist"]] if fields.get("artist") else None),
                                 ("dc.source", fields.get("source_url"))) if v}
        xmp.update(place_patch(fields))
        file_set = {k: fields[k] for k in ("description",) if k in fields}
        fp = host.safe_path(host.media_dir, rel)
        if xmp and not file_set and fp and not os.path.exists(os.path.splitext(fp)[0] + ".xmp"):
            # a sidecar first, so the XMP patch never rewrites the image itself
            made = core.update_file(rel, force=True)
            if not made.get("success"):
                return False, made.get("error", "")
        # the place fields reach the map module's places row through file.metadata_changed
        res = core.update_file(rel, set=file_set, xmp=xmp or None)
        if not res.get("success"):
            log.warning(f"metasrc: write failed for {rel}: {res.get('error')}")
        return res.get("success", False), ""

    def _write_cover(rel, url):
        """! @brief Download a book's cover and put it into the book.
        @return the error, "" on success."""
        try:
            res = host.get_service("books")["set_cover"](rel, reg.http_image(url))
        except Exception as e:
            res = {"success": False, "error": str(e)}
        if not res["success"]:
            log.warning(f"metasrc: cover for {rel}: {res.get('error')}")
        return "" if res["success"] else res.get("error") or "write failed"

    # -- routes ------------------------------------------------------------
    def _source_label(sid, label):
        """! @brief A source's name in the request's language: "metasrc.sources.<id>" in this
        module's catalog, the source's own label as the default."""
        return host.core.t("metasrc.sources." + str(sid).replace(".", "_"), label) if label else label

    def api_sources():
        listing = {k: [dict(s, label=_source_label(s["id"], s["label"])) for s in v]
                   for k, v in reg.listing().items()}
        return jsonify({"success": True, "sources": listing})

    def api_search():
        out, status = _search(request.get_json(force=True, silent=True) or {})
        return jsonify(out), status

    def _search(d):
        """! @brief api_search on a body -> (reply dict, HTTP status) (the Lookup dialog runs it too)."""
        kind, rel = d.get("kind"), d.get("rel_path") or ""
        if kind not in KINDS:
            return {"success": False, "error": "bad kind"}, 400
        try:
            query = _query(kind, rel, d.get("q"))
        except Exception as e:
            return {"success": False, "error": core.t("metasrc.ui.read_failed", None, error=e)}, 400
        srcs = [s for s in reg.for_kind(kind) if reg.available(s)
                and (not d.get("source") or s["id"] == d["source"])]
        def _one(s):
            try:
                out = s["search"](dict(query)) or []
                if not out and query.get("isbn") and not as_isbn(query["q"]):
                    out = s["search"](dict(query, isbn="")) or []
            except Exception as e:
                log.warning(f"metasrc {s['id']}: {e}")
                return [], f"{s['label']}: {e}"
            for c in out:
                reg.offer_cover((c.get("fields") or {}).get("cover"))
                c["source"] = s["id"]; c["source_label"] = s["label"]
            return out, ""
        cands, errors = [], []
        # ponytail: one thread per source, no cap - a handful of sources is the realistic max
        with ThreadPoolExecutor(max_workers=max(1, len(srcs))) as ex:
            for out, err in ex.map(_one, srcs):
                cands += out
                if err:
                    errors.append(err)
        for c in cands:      # the workers have no request: label them here
            c["source_label"] = _source_label(c.get("source"), c.get("source_label"))
        return {"success": True, "query": query["q"], "current": query["current"],
                "candidates": cands, "errors": errors}, 200

    def api_apply():
        d = request.get_json(force=True, silent=True) or {}
        kind, rel = d.get("kind"), d.get("rel_path") or ""
        if kind not in KINDS or not rel:
            return jsonify({"success": False, "error": "kind and rel_path required"}), 400
        fields = dict(d.get("fields") or {})
        src = reg.get(d.get("source") or "")
        if not reg.cover_offered(fields.get("cover")):
            fields.pop("cover", None)
        try:
            fields = reg.with_detail(src, d.get("id"), fields)
        except Exception as e:
            log.warning(f"metasrc detail {src['id']}: {e}")
        if kind != "book" or not host.has_service("books") \
                or host.get_service("books")["cover_state"](rel) == "fixed":
            fields.pop("cover", None)
        to_write = merge_fields(kind, _current(kind, rel), fields, bool(d.get("overwrite")))
        # tags go to the tagging module as the requester (skipped while it is off)
        tags = to_write.pop("tags", None)
        tagger = host.feature_api("tagging") if tags else None
        cover = to_write.pop("cover", None)
        if not to_write and tagger is None and not cover:
            return jsonify({"success": True, "written": {}, "note": core.t("metasrc.ui.nothing", None)})
        if to_write:
            ok, err = _write(kind, rel, to_write)
            if not ok:
                return jsonify({"success": False, "error": err or "write failed"}), 500
        out = {"success": True, "written": to_write, "refile": True}
        if cover:
            failed = _write_cover(rel, cover)
            if failed:
                out["cover_error"] = core.t("metasrc.ui.cover_failed", None, error=failed)
            else:
                to_write["cover"] = cover
        try:
            res = apply_tags(tagger, rel, tags)
        except PermissionError as e:              # FeatureDenied / the file's policies
            res = {"success": False, "tags": [], "error": str(e)}
        if res is not None:
            if res["tags"]:
                to_write["tags"] = res["tags"]
            if not res["success"]:
                out["tags_error"] = res.get("error")
                log.warning(f"metasrc: tags for {rel}: {res.get('error')}")
        core.audit("metasrc_apply", f"kind={kind} file={rel!r} source={d.get('source')!r} "
                                    f"fields={sorted(to_write)}")
        out["message"] = out.get("tags_error") or out.get("cover_error") or (core.t("metasrc.ui.applied", None, fields=", ".join(sorted(to_write)),
                                                          source=src["label"] if src else "")
                                                   if to_write else core.t("metasrc.ui.nothing", None))
        return jsonify(out)

    # -- Lookup for the open picture: the button for every front end, the desktop's dialog
    #    (the page's dialog and the book and music panes' Lookups are metasrc.js's) -----------
    T = lambda k, **p: core.t("metasrc.ui." + k, None, **p)

    def lookup_view():
        srcs = [s for s in reg.listing().get("photo", [])]
        opts = [["", T("all_sources")]] + [[s["id"], _source_label(s["id"], s["label"]) +
                                            ("" if s.get("available") else T("not_configured"))] for s in srcs]
        lines = [request.args.get("filename") or T("open_first")]
        if not any(s.get("available") for s in srcs):
            lines.append(T("no_sources"))
        return {"view": {"lines": lines, "options": {"sources": opts},
                         "disabled": [] if any(s.get("available") for s in srcs) else ["search"]}}

    def preview(f):
        parts = []
        for k, v in (f or {}).items():
            if v in (None, "", []):
                continue
            v = ", ".join(map(str, v[:12])) if isinstance(v, list) else v
            parts.append(f"{k}: {v}")
        return " | ".join(parts)[:400]

    def lookup_search(body):
        rel = (body or {}).get("filename") or ""
        out, _status = _search({"kind": "photo", "rel_path": rel, "q": body.get("q"), "source": body.get("source")})
        if not out.get("success"):
            return out
        items = [{"title": c.get("title") or "", "badge": c.get("source_label"), "image": c.get("thumb"),
                  "lines": [x for x in (c.get("subtitle"), preview(c.get("fields"))) if x],
                  "actions": [ui.row_action(T("use"), url="/api/metasrc/apply", variant="ok",
                                            body={"kind": "photo", "rel_path": rel, "source": c.get("source"),
                                                  "id": c.get("id"), "fields": c.get("fields"),
                                                  "overwrite": bool(body.get("overwrite"))})]}
                 for c in out["candidates"]]
        view = {"items": items, "list": [{"text": e, "tone": "warn"} for e in out.get("errors") or []]}
        if not items:
            view["note"] = T("no_matches")
        return {"success": True, "form": {"id": "search", "values": {"q": out.get("query") or ""}, "result": view}}
    # the desktop app's Lookup dialog (the page opens its own: metasrc.js)
    host.add_panel("metasrc_lookup", T("title"), place="dialog", feature="metasrc", web=False, blocks=[
        ui.status(lookup_view, id="file"),
        ui.form("search", [ui.field("q", T("search"), placeholder=T("search_ph")),
                           ui.field("source", "", "select", options_from="sources", default=""),
                           ui.field("overwrite", T("overwrite"), "toggle", help=T("overwrite_title"))],
                actions=[ui.action("search", T("search"), run=lookup_search, level="read", variant="primary",
                                   busy=T("searching"))]),
    ])
    host.add_button("description_tools", "metasrc_lookup", "\U0001F50E " + T("lookup"), needs="file",
                    feature="metasrc", level="read", variant="neutral", title=T("photo_title"),
                    web_call="metasrcOpen('photo')", desktop="metasrc_lookup")

    host.add_route("/api/metasrc/sources", api_sources, feature="metasrc")
    host.add_route("/api/metasrc/search", api_search, methods=["POST"], feature="metasrc")
    host.add_route("/api/metasrc/apply", api_apply, methods=["POST"], feature="metasrc", level="write")
    host.logger.info("metasrc: registry + routes registered")
