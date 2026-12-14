"""! @file
@brief Custom metadata fields: how a module reads and writes its own data in any
metadata container (XMP, EXIF, IPTC, PNG text, a module's own such as audio tags)
without a change to the core or to this module.

Two levels, both on the `metadata` service (host.get_service("metadata")):

- Container keys, "<container>:<key>": "xmp:dc:title", "xmp:mwg-kw:Keywords/...",
  "exif:Artist", "iptc:Keywords", "png:chara", "audio:TXXX:mood". A read returns
  exactly the keys asked for ("<container>:*" for all of one container) as JSON-safe
  values; a write goes through core update_file(patch=...), so history, caches,
  events and the search index follow it. What may be written is what the schemas
  declare: a module adds its own with declare_xmp_namespace / declare_exif_tag /
  declare_iptc_dataset (PNG text keywords and module containers are free-form).

- Declared fields, one logical value with one or more homes: declare_field("card",
  homes=["png:chara", "xmp:chara:Card"], codec="base64json"). A read takes the first
  home that has a value (or a `merge` fn over all of them); a write puts the value
  in every home the file can hold (a JXL has no PNG chunks). This is the MWG idea -
  one value, several standard places - for fields the MWG never named.

This module keeps writes from corrupting files and filters reads; it does not
interpret values. Interpretation (tag hierarchy, ratings, a character card's
contents) belongs to the module that declared the field.
"""
import base64
import json
import os
import shutil
import tempfile
import threading

from optional_deps import optional_import

from . import (exif_fields, exif_import, exiv2_keys, iptc_import, mwg_sync, png_text,
               xmp_export, xmp_fields, xmp_import)

# xmp_import already reports a missing pyexiv2; this probe stays quiet.
pyexiv2, _HAVE_PYEXIV2 = optional_import("pyexiv2", quiet=True)


class Container:
    """! @brief One place metadata lives: how to address, read and write its keys."""

    def __init__(self, name, *, read, write=None, applies=None, canon=None, writable=None,
                 feature=None, label=None, module_id=None, description=""):
        """! @brief A metadata container with its read and write functions."""
        self.name = name
        self.label = label or name
        self.description = description
        self.feature = feature
        self.module_id = module_id
        self._read = read              # fn(abs, [canonical keys] | None) -> {canonical: value}
        self.write = write             # fn(abs, {canonical: value | None}) -> result, or None
        self._applies = applies        # fn(abs) -> bool: can this file hold the container
        self._canon = canon            # fn(key) -> canonical key, or None when malformed
        self._writable = writable      # fn(canonical) -> bool

    def applies(self, path):
        """! @brief True when the file can hold this container."""
        try:
            return True if self._applies is None else bool(self._applies(path))
        except Exception:
            return False

    def canon(self, key):
        """! @brief A key in this container's canonical form."""
        return key if self._canon is None else self._canon(key)

    def writable(self, ckey):
        """! @brief True when a canonical key can be written."""
        if self._writable is None:
            return True
        try:
            return bool(self._writable(ckey))
        except Exception:
            return False

    def read(self, path, ckeys=None):
        """! @brief Read canonical keys of a file (all when None)."""
        return self._read(path, ckeys) if self.applies(path) else {}

    def info(self):
        """! @brief The container as JSON for the catalog."""
        return {"name": self.name, "label": self.label, "description": self.description,
                "feature": self.feature, "module_id": self.module_id,
                "writable": self.write is not None}


# -- codecs: raw container value <-> the field's value ---------------------------------
def _b64json_decode(raw):
    """! @brief Decode base64 JSON."""
    return json.loads(base64.b64decode(str(raw).strip()).decode("utf-8"))


def _b64json_encode(v):
    """! @brief Encode a value as base64 JSON."""
    return base64.b64encode(json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                            .encode("utf-8")).decode("ascii")


def _to_bool(raw):
    """! @brief A raw value as a bool."""
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


## @brief name -> (decode(raw) -> value, encode(value) -> raw).
CODECS = {
    "text": (lambda r: r, lambda v: v),
    "int": (lambda r: int(str(r).strip()), lambda v: str(int(v))),
    "float": (lambda r: float(str(r).strip()), lambda v: repr(float(v))),
    "bool": (_to_bool, lambda v: "True" if v else "False"),
    "json": (lambda r: json.loads(r), lambda v: json.dumps(v, ensure_ascii=False,
                                                           separators=(",", ":"))),
    "base64json": (_b64json_decode, _b64json_encode),
}


class Home:
    """! @brief One place a declared field lives, with its own codec."""

    def __init__(self, container, key, decode, encode):
        """! @brief A field's home: container, key and codec."""
        self.container, self.key, self.decode, self.encode = container, key, decode, encode

    @property
    def ref(self):
        """! @brief The home as "container:key"."""
        return f"{self.container}:{self.key}"


class Field:
    """! @brief A module's logical metadata field (see Registry.declare_field)."""

    def __init__(self, name, homes, *, label, feature, merge, write_to, index, module_id,
                 description):
        """! @brief A registered custom field."""
        self.name, self.homes, self.label, self.feature = name, homes, label, feature
        self.merge, self.write_to, self.index = merge, write_to, index
        self.module_id, self.description = module_id, description

    def info(self):
        """! @brief The field as JSON for the catalog."""
        return {"name": self.name, "label": self.label, "description": self.description,
                "feature": self.feature, "module_id": self.module_id,
                "homes": [h.ref for h in self.homes], "write_to": self.write_to}


def jsonable(v):
    """! @brief A value JSON can carry: bytes as base64 text, tuples as lists, anything
    else unknown as its str()."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, (bytes, bytearray)):
        return base64.b64encode(bytes(v)).decode("ascii")
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    return str(v)


def split_key(ref):
    """! @brief "xmp:dc:title" -> ("xmp", "dc:title"); ("", ref) without a container."""
    c, sep, k = str(ref or "").partition(":")
    return (c, k) if sep else ("", ref)


# -- the built-in containers --------------------------------------------------------
def _xmp_canon(key):
    """! @brief "dc:title" / "dc.title" / "Xmp.dc.title" / struct paths -> "Xmp.dc.title"."""
    t = str(key or "").strip()
    if t[:4] in ("Xmp.", "Xmp:"):
        t = t[4:]
    cut = min((i for i in (t.find("."), t.find(":")) if i >= 0), default=-1)
    if cut <= 0 or cut == len(t) - 1:
        return None
    head, path = t[:cut], t[cut + 1:]
    if "/" not in path and "[" not in path:
        path = path.replace(":", ".")
    return f"Xmp.{head}.{path}"


def _xmp_display(token):
    """! @brief "Xmp.dc.title" -> "dc:title" (struct paths keep their own separators)."""
    head, _, path = token[4:].partition(".")
    return f"{head}:{path}"


def _xmp_read(path, ckeys):
    """! @brief Read XMP keys of a file: its sidecar, which the metadata module fills from
    the file's legacy blocks when the file is indexed. A file without one (not indexed
    yet, a sidecar removed) reads as what its own blocks say: the embedded packet with
    the IPTC / EXIF / Windows values adopted over it (mwg_sync.legacy_values)."""
    raw, _src = xmp_import._read_raw_xmp(path)
    raw = raw or {}
    if not os.path.exists(mwg_sync.sidecar_path(path)) and os.path.isfile(path):
        try:
            raw = {**mwg_sync.tokens(raw), **mwg_sync.legacy_values(path)}
        except Exception:
            pass
    if ckeys is None:
        return dict(raw)
    return {k: raw[k] for k in ckeys if k in raw}


def _exif_canon(key):
    """! @brief An EXIF key in canonical form, or None."""
    k = str(key or "").strip()
    if not k:
        return None
    if k.startswith("Exif."):
        _g, f = exiv2_keys.field_for_key(k)
        return f.name if f is not None else k
    return k


def _exif_read(path, ckeys):
    """! @brief Read EXIF keys of a file."""
    vals = exif_import.read_values(path)
    raw = None
    out = {}
    for k in (ckeys if ckeys is not None else list(vals)):
        if k in vals:
            out[k] = vals[k]
        elif k.startswith("Exif."):
            if raw is None:
                raw = exif_import._read_raw_exif(path)[0] or {}
            if k in raw:
                out[k] = raw[k]
    return out


def _exif_writable(ckey):
    """! @brief True when an EXIF key can be written."""
    _g, f = exif_fields.field_by_tagname(ckey)
    return f is not None and f.writable


def _iptc_canon(key):
    """! @brief An IPTC key in canonical form, or None."""
    k = str(key or "").strip()
    if not k:
        return None
    return k if k.startswith("Iptc.") else f"Iptc.Application2.{k}"


def _iptc_read(path, ckeys):
    """! @brief Read IPTC keys of a file."""
    raw, _src = iptc_import._read_raw_iptc(path)
    raw = raw or {}
    if ckeys is None:
        return dict(raw)
    return {k: raw[k] for k in ckeys if k in raw}


def _png_read(path, ckeys):
    """! @brief Read PNG text keys of a file."""
    try:
        return png_text.read_text(path, ckeys)
    except png_text.PNGError:
        return {}


def _write_path(path):
    """! @brief The file to rewrite for library file `path`: its tier object when it is a
    tier link. Replacing the link itself would pull the whole file back into media/
    and strand the object on its tier."""
    try:
        import tiering
        return tiering.write_target(path)
    except Exception:
        return path


def _swap_write(path, apply, verify):
    """! @brief Write a media file safely: apply(copy) on a copy beside it, verify(copy)
    must say None (else it is the error), then the copy replaces the original. The
    original is never opened for writing, so a failure anywhere leaves it as it was.
    A tier link's object is rewritten in place (the link stays a link)."""
    path = _write_path(path)
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".", suffix=os.path.splitext(path)[1] + ".tmp", dir=folder)
    os.close(fd)
    try:
        shutil.copy2(path, tmp)
        apply(tmp)
        err = verify(tmp)
        if err:
            return err
        with open(tmp, "rb+") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        tmp = None
        return None
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


## @brief Why a key was not read / written: code -> the English reason. The HTTP API
# shows them in the user's language ("metadata.msg.skip.<code>"); the code rides along.
SKIP_REASONS = {
    "unknown": "unknown field or container",
    "malformed": "malformed key",
    "wildcard": "a wildcard cannot be written",
    "not_writable": "not writable (declare it first)",
    "no_container": "this file has no {container} metadata",
    "no_home": "no home of this field fits this file",
    "encode": "{home}: cannot encode ({error})",
    "nothing": "nothing writable",
}


def _skip(key, code, **params):
    """! @brief A skipped-key entry: {key, reason (English), code, params}."""
    return {"key": key, "reason": SKIP_REASONS[code].format(**params), "code": code, "params": params}


class Registry:
    """! @brief Containers and declared fields; the `metadata` service wraps one."""

    def __init__(self, update_file=None, logger=None):
        """! @brief An empty registry with the built-in containers."""
        self._update_file = update_file
        self._log = logger
        self._lock = threading.Lock()
        self.containers = {}
        self.fields = {}
        self.iptc_writable = set()
        self._builtin()

    # -- containers -------------------------------------------------------------------
    def _builtin(self):
        """! @brief Register the built-in containers."""
        self.containers["xmp"] = Container(
            "xmp", label="XMP", feature="meta.xmp", read=_xmp_read, canon=_xmp_canon,
            writable=lambda k: xmp_export._normalize_token(k) is not None,
            write=True, description="XMP sidecar (else the embedded packet): any namespace "
                                    "for reading; schema and declared properties for writing")
        self.containers["exif"] = Container(
            "exif", label="EXIF", feature="meta.exif", read=_exif_read, canon=_exif_canon,
            writable=_exif_writable, write=True,
            description="EXIF tags by schema name (or exiv2 key to read any tag)")
        self.containers["iptc"] = Container(
            "iptc", label="IPTC", feature="meta.iptc", read=_iptc_read, canon=_iptc_canon,
            writable=lambda k: k in self.iptc_writable, write=self._iptc_write,
            applies=lambda p: not p.lower().endswith((".xmp", ".jxl")),
            description="IPTC-IIM datasets; writable once a module declares them")
        self.containers["png"] = Container(
            "png", label="PNG text", feature="meta.png", read=_png_read,
            canon=lambda k: k if png_text._valid_keyword(k) else None,
            write=png_text.write_text, applies=png_text.is_png,
            description="PNG tEXt / zTXt / iTXt chunks by keyword (character cards, "
                        "generation parameters)")

    def register_container(self, name, *, read, write=None, applies=None, canon=None,
                           writable=None, feature=None, label=None, module_id=None,
                           description="", register_writer=None):
        """! @brief Add a container a module owns (audio tags, a sidecar format of its own).
        @param read      fn(abs, [keys] | None) -> {key: value}; None means every key.
        @param write     fn(abs, {key: value | None}) -> {"success", "written", "deleted",
                         "skipped", "error"?}. It must leave the file intact on failure.
        @param applies   fn(abs) -> bool: whether a file can hold this container.
        @param canon     fn(key) -> canonical key or None (malformed).
        @param writable  fn(canonical key) -> bool (default: every key).
        @param feature   the permission a user needs on its keys (read / write).
        """
        if not name or ":" in name or name in self.containers:
            raise ValueError(f"metadata container {name!r} is invalid or taken")
        c = Container(name, read=read, write=write, applies=applies, canon=canon,
                      writable=writable, feature=feature, label=label, module_id=module_id,
                      description=description)
        self.containers[name] = c
        if write is not None and register_writer is not None:
            register_writer(name, write)
        return c

    # -- declarations -----------------------------------------------------------------
    def declare_xmp_namespace(self, prefix, uri, *, fields=(), title=None, description="",
                              open=False):
        """! @brief Make a module's XMP namespace readable in the editors and writable.
        @param fields  [{"name", "dtype"="string", "is_list"=False, "note"}] or XMPField.
        @param open    every property under the prefix is writable (struct paths too).
        """
        flds = [f if isinstance(f, xmp_fields.XMPField) else
                xmp_fields.XMPField(f["name"], f.get("dtype", xmp_fields.TYPE_STRING),
                                    writable=True, is_list=bool(f.get("is_list")),
                                    note=f.get("note", ""))
                for f in fields]
        ns = xmp_export.declare_namespace(prefix, uri, title=title, description=description,
                                          fields=flds, open=open)
        if pyexiv2 is not None:
            try:
                pyexiv2.registerNs(uri, prefix)
            except Exception:
                pass  # already registered with exiv2
        return ns

    def declare_exif_tag(self, group, tag_id, name, dtype="string", **kw):
        """! @brief A private / vendor EXIF tag, validated and written like a built-in one.
        @param group  "Image", "Photo", "GPSInfo" or "Iop".
        @param kw     the other EXIFField attributes (values, length, count, note, ...).
        """
        fld = exif_fields.declare_tag(group, exif_fields.EXIFField(int(tag_id), name, dtype, **kw))
        exiv2_keys.learn_tag(group, fld.tag_id)
        return fld

    def declare_iptc_dataset(self, key):
        """! @brief Allow writes of an IPTC-IIM dataset exiv2 knows ("Iptc.Application2.
        Headline"; a bare name means Application2). IPTC is legacy: the app writes it only
        for what a module asks for, keeping MWG's description / keyword copies in step."""
        ck = _iptc_canon(key)
        if ck is None:
            raise ValueError(f"malformed IPTC dataset {key!r}")
        self.iptc_writable.add(ck)
        return ck

    def declare_field(self, name, homes, *, codec="text", decode=None, encode=None,
                      merge=None, write_to="all", label=None, feature=None, index=False,
                      module_id=None, description=""):
        """! @brief A logical field with one or more homes (see the file comment).
        @param homes     ["png:chara", {"key": "xmp:chara:Card", "codec": "json"}, ...];
                         a dict may carry its own codec / decode / encode.
        @param codec     the default codec name (CODECS) for the homes.
        @param decode    fn(raw) -> value, overrides the codec's.
        @param encode    fn(value) -> raw, overrides the codec's.
        @param merge     fn({home ref: value}) -> value over every home that has one;
                         default: the first home in order that has a value.
        @param write_to  "all": every home the file can hold; "first": the first such.
        @param feature   permission a user needs to read / write it through the HTTP API
                         (default: the containers' own features).
        @param index     True: the search index holds its text (meta:<name>:<value>);
                         fn(value) -> {subkey: text} indexes each as <name>.<subkey>.
        """
        if not name or ":" in name:
            raise ValueError(f"field name {name!r} must be non-empty without ':'")
        if write_to not in ("all", "first"):
            raise ValueError("write_to must be 'all' or 'first'")
        built = []
        for h in homes or ():
            spec = h if isinstance(h, dict) else {"key": h}
            c, k = split_key(spec["key"])
            cont = self.containers.get(c)
            if cont is None:
                raise ValueError(f"field {name}: unknown container in {spec['key']!r}")
            ck = cont.canon(k)
            if ck is None:
                raise ValueError(f"field {name}: malformed key {spec['key']!r}")
            dec, enc = CODECS[spec.get("codec", codec)]
            built.append(Home(c, ck, spec.get("decode") or decode or dec,
                              spec.get("encode") or encode or enc))
        if not built:
            raise ValueError(f"field {name}: no homes")
        with self._lock:
            cur = self.fields.get(name)
            if cur is not None and cur.module_id != module_id:
                raise ValueError(f"field {name!r} is declared by {cur.module_id or 'core'}")
            self.fields[name] = Field(name, built, label=label or name, feature=feature,
                                      merge=merge, write_to=write_to, index=index,
                                      module_id=module_id, description=description)
        return self.fields[name]

    # -- addressing -------------------------------------------------------------------
    def resolve(self, ref):
        """! @brief What a request key names: ("field", Field, None), ("key", Container,
        canonical key), ("all", Container, None) for "<container>:*", or (None, None,
        reason)."""
        if ref in self.fields:
            return "field", self.fields[ref], None
        c, k = split_key(ref)
        cont = self.containers.get(c)
        if cont is None:
            return None, None, SKIP_REASONS["unknown"]
        if k == "*":
            return "all", cont, None
        ck = cont.canon(k)
        if ck is None:
            return None, None, SKIP_REASONS["malformed"]
        return "key", cont, ck

    def features_for(self, ref):
        """! @brief The permission keys a request key needs (a field without its own feature
        needs every one of its homes' containers')."""
        kind, obj, _ck = self.resolve(ref)
        if kind == "field":
            if obj.feature:
                return [obj.feature]
            return sorted({self.containers[h.container].feature for h in obj.homes
                           if self.containers[h.container].feature})
        if kind in ("key", "all"):
            return [obj.feature] if obj.feature else []
        return []

    # -- reading ----------------------------------------------------------------------
    def read(self, path, refs):
        """! @brief The requested keys of one file, JSON-safe.
        @param refs  field names, "<container>:<key>" or "<container>:*".
        @return {"values": {ref: value or None}, "unknown": [{key, reason}]}; a
                "<container>:*" request adds every key it holds as "<container>:<key>".
                Each container is read once however many keys ask for it.
        """
        want, unknown = {}, []
        plan = []
        for ref in refs or ():
            kind, obj, ck = self.resolve(ref)
            if kind is None:
                unknown.append({"key": ref, "reason": ck})
                continue
            plan.append((ref, kind, obj, ck))
            if kind == "field":
                for h in obj.homes:
                    want.setdefault(h.container, set()).add(h.key)
            elif kind == "key":
                want.setdefault(obj.name, set()).add(ck)
            else:
                want[obj.name] = None
        got = {}
        for cname, keys in want.items():
            try:
                got[cname] = self.containers[cname].read(path, None if keys is None else sorted(keys))
            except Exception as e:
                if self._log:
                    self._log.warning(f"metadata read {cname} {path}: {e}")
                got[cname] = {}
        values = {}
        for ref, kind, obj, ck in plan:
            if kind == "key":
                values[ref] = jsonable(got.get(obj.name, {}).get(ck))
            elif kind == "all":
                for k, v in (got.get(obj.name) or {}).items():
                    shown = _xmp_display(k) if obj.name == "xmp" else k
                    values[f"{obj.name}:{shown}"] = jsonable(v)
            else:
                values[ref] = jsonable(self._field_value(obj, got))
        return {"values": values, "unknown": unknown}

    def _field_value(self, fld, got):
        """! @brief A field's value from the values read from its homes."""
        found = {}
        for h in fld.homes:
            raw = (got.get(h.container) or {}).get(h.key)
            if raw is None or raw == "" or raw == []:
                continue
            try:
                found[h.ref] = h.decode(raw)
            except Exception as e:
                if self._log:
                    self._log.warning(f"metadata field {fld.name}: {h.ref} does not decode: {e}")
                continue
            if fld.merge is None:
                return found[h.ref]
        if fld.merge is None or not found:
            return None
        return fld.merge(found)

    # -- writing ----------------------------------------------------------------------
    def plan_write(self, path, values):
        """! @brief A {ref: value} write as an update_file patch.
        @return (patch {container: {key: raw | None}}, skipped [{key, reason}])."""
        patch, skipped = {}, []
        for ref, value in (values or {}).items():
            kind, obj, ck = self.resolve(ref)
            if kind is None or kind == "all":
                code = next((c for c, r in SKIP_REASONS.items() if r == ck), "wildcard")
                skipped.append(_skip(ref, code))
                continue
            if kind == "key":
                if obj.write is None or not obj.writable(ck):
                    skipped.append(_skip(ref, "not_writable"))
                elif not obj.applies(path):
                    skipped.append(_skip(ref, "no_container", container=obj.name))
                else:
                    patch.setdefault(obj.name, {})[ck] = value
                continue
            homes = [h for h in obj.homes if self.containers[h.container].applies(path)
                     and self.containers[h.container].writable(h.key)]
            if obj.write_to == "first":
                homes = homes[:1]
            if not homes:
                skipped.append(_skip(ref, "no_home"))
                continue
            for h in homes:
                try:
                    raw = None if value is None else h.encode(value)
                except Exception as e:
                    skipped.append(_skip(ref, "encode", home=h.ref, error=str(e)))
                    continue
                patch.setdefault(h.container, {})[h.key] = raw
        return patch, skipped

    def write(self, target, path, values, **kw):
        """! @brief Write {ref: value} (None deletes) through core update_file.
        @param target  what update_file addresses (a rel path).
        @param path    the file's absolute path (to see which containers it can hold).
        @return update_file's result plus "skipped"."""
        patch, skipped = self.plan_write(path, values)
        if not patch:
            return {"success": not skipped, "changed": [], "skipped": skipped,
                    **({"error": SKIP_REASONS["nothing"], "error_code": "nothing"} if skipped else {})}
        if "xmp" in patch and not os.path.exists(os.path.splitext(path)[0] + ".xmp"):
            # the sidecar is where the app keeps XMP: a property written into the media
            # file's own packet would be shadowed by the sidecar the next edit creates
            made = self._update_file(target, force=True)
            if not made.get("success"):
                return {**made, "skipped": skipped}
        out = self._update_file(target, patch=patch, **kw)
        out["skipped"] = skipped + [
            {"key": f"{c}:{s.get('key') or s.get('token') or s.get('tag')}", "reason": s.get("reason")}
            for c in patch for s in ((out.get(c) or {}).get("skipped") or [])]
        return out

    def _iptc_write(self, path, patch):
        """! @brief IPTC datasets into the media file, on a copy that is checked first."""
        result = {"success": False, "written": [], "deleted": [], "skipped": []}
        if pyexiv2 is None:
            result["error"] = "pyexiv2 unavailable"
            return result
        sets = {k: (v if isinstance(v, list) else str(v)) for k, v in patch.items() if v is not None}
        dels = [k for k, v in patch.items() if v is None]

        def apply(tmp):
            """! @brief Write the values into the temp copy."""
            with pyexiv2.Image(tmp) as img:
                img.modify_iptc({**sets, **{k: None for k in dels}})

        def verify(tmp):
            """! @brief True when the temp copy reads back the written values."""
            with pyexiv2.Image(tmp) as img:
                back = img.read_iptc() or {}
            def norm(x):
                """! @brief A value as a list of strings."""
                return [str(i) for i in x] if isinstance(x, list) else [str(x)]
            for k, v in sets.items():
                if k not in back or norm(back[k]) != norm(v):
                    return f"verification failed: {k} did not read back"
            if any(k in back for k in dels):
                return "verification failed: a deleted dataset is still there"
            return None
        try:
            err = _swap_write(path, apply, verify)
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        if err:
            result["error"] = err
            return result
        result.update(success=True, written=sorted(sets), deleted=sorted(dels))
        return result

    # -- the search index -------------------------------------------------------------
    def index_rows(self, path):
        """! @brief (ns, tag, value) rows for the metadata search index: short PNG text
        chunks and every declared field with `index`."""
        rows = []
        try:
            for k, v in (_png_read(path, None) if png_text.is_png(path) else {}).items():
                if v and len(v) <= 2000:
                    rows.append(("png", k, v))
        except Exception:
            pass
        idx = [f for f in self.fields.values() if f.index]
        if not idx:
            return rows
        vals = self.read(path, [f.name for f in idx])["values"]
        for f in idx:
            v = vals.get(f.name)
            if v in (None, "", [], {}):
                continue
            try:
                parts = f.index(v) if callable(f.index) else {"": v}
            except Exception:
                continue
            for sub, text in (parts or {}).items():
                if text in (None, ""):
                    continue
                if not isinstance(text, str):
                    text = json.dumps(text, ensure_ascii=False) if isinstance(text, (dict, list)) else str(text)
                rows.append(("field", f"{f.name}.{sub}" if sub else f.name, text[:2000]))
        return rows

    def catalog(self):
        """! @brief The containers and declared fields, for the UI and the API docs."""
        return {"containers": [c.info() for c in self.containers.values()],
                "fields": [f.info() for f in self.fields.values()]}