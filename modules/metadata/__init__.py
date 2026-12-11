"""! @file
@brief The metadata module (core): EXIF / IPTC / XMP readers and writers, the
editors and their controls tabs, the meta.* permissions, the schema / read
endpoints and the metadata search index and the taken-date editor (dates.py).
Keywords (keywords.py): the mwg-kw keyword tree, the flat keyword list and the
other hierarchical keyword stores, read and written for any file as plain strings.
Custom fields (custom_fields.py): any module reads and writes its own keys in
XMP / EXIF / IPTC / PNG text / a container it registers through the `metadata`
service. Writes go through core update_file.
"""

import os
import threading
from types import SimpleNamespace

from flask import g, request, jsonify

from . import (exif_fields, iptc_fields, xmp_fields,
               exif_import, iptc_import, xmp_import, exif_export, xmp_export)
from . import custom_fields, dates, keywords, png_text


def register(host):
    def tr(key, **params):
        """! @brief This module's text `key` ("metadata.<key>" in locales/) in the request's language."""
        return host.core.t("metadata." + key, None, **params)

    host.register_feature("metadata_tabs", "Metadata editors",
                          section="metadata_tabs", section_label="Metadata editors",
                          default="read")
    # one permission per format: read = see the tab, write = edit
    for key, label in (("meta.exif", "EXIF (read=view, write=edit)"),
                       ("meta.iptc", "IPTC (read=view, write=edit)"),
                       ("meta.xmp",  "XMP (read=view, write=edit)")):
        host.register_feature(key, label, section="metadata_tabs",
                              section_label="Metadata editors",
                              default="read",
                              role_defaults={"viewer": "read", "uploader": "block"})

    host.register_feature("meta.png", "PNG text chunks (read=view, write=edit)",
                          section="metadata_tabs", section_label="Metadata editors",
                          default="read", role_defaults={"viewer": "read", "uploader": "block"})

    for name in ("exif_editor", "iptc_editor", "xmp_editor"):
        host.add_asset(f"{name}.css", kind="css", module_id="metadata")
        host.add_asset(f"{name}.js", kind="js", module_id="metadata")
    # the three controls tabs: each pane's editor object loads the open file when its tab shows
    host.register_controls_pane("exif", "exif_editor.html", feature="meta.exif", label="EXIF", loader="exifEditor")
    host.register_controls_pane("iptc", "iptc_editor.html", feature="meta.iptc", label="IPTC", loader="iptcEditor")
    host.register_controls_pane("xmp",  "xmp_editor.html",  feature="meta.xmp",  label="XMP",  loader="xmpEditor")

    m = host.core
    registry = custom_fields.Registry(update_file=m.update_file, logger=host.logger)
    for _cname in ("png", "iptc"):
        m.register_container_writer(_cname, registry.containers[_cname].write)

    # MWG: a description / keyword edit also updates the copies already inside the
    # media file (EXIF ImageDescription, IPTC Caption-Abstract / Keywords, Windows
    # XPComment / XPKeywords, embedded XMP). Off = the sidecar only.
    host.add_config_key("metadata_mwg_sync", default=True,
                        validate=lambda v: str(v).strip().lower() not in ("0", "false", "no", "off", ""))
    host.add_settings_field(key="metadata_mwg_sync",
                            label="Keep description and keywords inside the file in step (MWG)",
                            kind="toggle", pane="general", section="defaults",
                            help="Updates EXIF / IPTC / Windows / embedded XMP copies the file already has. "
                                 "Off: only the .xmp sidecar is written.")

    def _schema(fields_mod):
        return lambda: jsonify({"success": True, "schema": fields_mod.schema_dict()})

    def _reader(read_fn, tag):
        def view():
            data = request.get_json(force=True, silent=True) or {}
            fp, err = m.resolve_media(data.get("filename", ""))
            if err:
                return err
            try:
                return jsonify({"success": True, "data": read_fn(fp)})
            except Exception as e:
                host.logger.error(f"api_{tag}_read: {e}")
                return jsonify({"success": False, "error": str(e)}), 500
        return view

    host.add_route("/api/exif/schema", _schema(exif_fields), endpoint="meta_exif_schema")
    host.add_route("/api/iptc/schema", _schema(iptc_fields), endpoint="meta_iptc_schema")
    host.add_route("/api/xmp/schema",  _schema(xmp_fields),  endpoint="meta_xmp_schema")
    host.add_route("/api/exif/read", _reader(exif_import.read_exif, "exif"),
                   methods=["POST"], endpoint="meta_exif_read", feature="meta.exif")
    host.add_route("/api/iptc/read", _reader(iptc_import.read_iptc, "iptc"),
                   methods=["POST"], endpoint="meta_iptc_read", feature="meta.iptc")
    host.add_route("/api/xmp/read", _reader(xmp_import.read_xmp, "xmp"),
                   methods=["POST"], endpoint="meta_xmp_read", feature="meta.xmp")

    ## @brief POST /api/metadata/write {kind: "exif" | "xmp", filename, patch},
    # forwarded here by manager; the write is core update_file.
    def metadata_write(kind, filename, patch):
        fp, err = m.resolve_media(filename or "")
        if err:
            return err
        if not isinstance(patch, dict):
            return jsonify({"success": False, "error": tr("msg.patch_object")}), 400
        if kind not in ("exif", "xmp"):
            # IPTC is read-only
            return jsonify({"success": False,
                            "error": tr("msg.write_unsupported", kind=kind)}), 400
        try:
            result = m.update_file(fp, **{kind: patch})
            res = result.get(kind) or {"success": False, "error": result.get("error")}
            return jsonify({"success": res.get("success", False), "result": res})
        except Exception as e:
            host.logger.error(f"metadata_write {filename}: {e}")
            return jsonify({"success": False, "error": str(e)}), 500

    # service: the writer, for the manager shim and other modules
    host.provide_service("metadata_write", metadata_write)
    ## @brief Raw EXIF / XMP writers for modules (rating -> EXIF Rating, metasrc -> dc:*),
    # through core update_file.
    def _patch_writer(kind):
        def write(fp, patch, history=True):
            out = m.update_file(fp, history=history, **{kind: patch})
            return out.get(kind) or {"success": False, "error": out.get("error")}
        return write
    host.provide_service("exif", {"read": exif_import.read_exif,
                                  "write": _patch_writer("exif"),
                                  # (raw tag dict, ...) as exiv2 reads it, for feature extractors
                                  "read_raw": exif_import._read_raw_exif,
                                  # a container JXL's Exif box as bare TIFF bytes (exiv2 refuses the JXL)
                                  "jxl_blob": exif_import._jxl_exif_blob,
                                  # where an EXIF edit of `path` can be written (a JXL: its sidecar)
                                  "writable_target": exif_export._writable_target})
    host.provide_service("xmp", {"write": _patch_writer("xmp"),
                                 # rewrite a damaged sidecar (a backup kept when it can't be read)
                                 "repair_sidecar": xmp_export.repair_sidecar,
                                 # (lat, lon) from sidecar / EXIF / embedded XMP, or None
                                 "read_gps": xmp_import.read_gps,
                                 # value -> XMP tokens / text, for building write patches
                                 "gps": xmp_fields.gps_xmp, "date": xmp_fields.xmp_date,
                                 # a source file's capture date + GPS as XMP tokens
                                 "capture": exif_import.capture_xmp})
    # every tag a file carries, per standard (EXIF groups / IPTC records / XMP namespaces)
    host.provide_service("metadata_readers", {"exif": exif_import.read_exif, "iptc": iptc_import.read_iptc,
                                              "xmp": xmp_import.read_xmp})
    # read a file through exiv2 surviving malformed XMP: `with open(p) as img:`
    # gives a pyexiv2.Image (read-only stand-in when its XMP had to be cleaned)
    host.provide_service("exiv2", {"open": xmp_import.open_image})
    # field schemas, for modules mapping external fields (gallery-dl)
    host.provide_service("metadata_schema", {"exif": exif_fields.schema_dict,
                                             "iptc": iptc_fields.schema_dict,
                                             "xmp": xmp_fields.schema_dict})


    # Metadata search index: every EXIF / IPTC / XMP field of every image as
    # (ns, tag, value):
    #   meta:<tag>:<value>   any namespace
    #   exif:<tag>:<value>   one namespace (also iptc:, xmp:)
    #   meta:<tag>           the tag is present
    # Rebuilt per file after indexing and after a metadata write; backfill with
    # POST /api/metadata/reindex.
    host.add_table("""
        CREATE TABLE IF NOT EXISTS metadata_index (
            rel_path TEXT NOT NULL,
            ns       TEXT NOT NULL,     -- exif | iptc | xmp
            tag      TEXT NOT NULL,     -- Make, Keywords, dc:creator ...
            value    TEXT NOT NULL,
            PRIMARY KEY (rel_path, ns, tag)
        );
        CREATE INDEX IF NOT EXISTS idx_meta_tag ON metadata_index(tag COLLATE NOCASE, value COLLATE NOCASE);
    """, kind="cache")  # rebuilt from each file's EXIF / IPTC / XMP

    def _flatten(fp):
        rows = []
        for ns, reader, key in (("exif", exif_import.read_exif, "groups"),
                                ("iptc", iptc_import.read_iptc, "records"),
                                ("xmp", xmp_import.read_xmp, "namespaces")):
            try:
                data = reader(fp) or {}
            except Exception:
                continue
            for grp in data.get(key) or []:
                pre = (grp.get("ns") + ":") if ns == "xmp" and grp.get("ns") else ""
                for f in grp.get("fields") or []:
                    if not f.get("present"):
                        continue
                    v = f.get("display", f.get("raw"))
                    if isinstance(v, (list, tuple)):
                        v = ", ".join(str(x) for x in v)
                    v = str(v).strip() if v is not None else ""
                    if v:
                        rows.append((ns, pre + f["name"], v[:2000]))
                for u in grp.get("unknown") or []:
                    v = u.get("raw")
                    if v not in (None, ""):
                        rows.append((ns, pre + str(u.get("name")), str(v)[:2000]))
        try:
            rows += registry.index_rows(fp)
        except Exception as e:
            host.logger.warning(f"metadata index custom fields {fp}: {e}")
        return rows

    def index_file(rel_path, abs_path=None):
        fp = abs_path or m.resolve_media(rel_path)[0]
        if not fp:
            return 0
        rows = _flatten(fp)
        m.update_file(rel_path, table="metadata_index", remove=True, dont_write=True, commit=False)
        for ns, tag, val in rows:
            m.update_file(rel_path, table="metadata_index", key={"ns": ns, "tag": tag},
                          set={"value": val}, dont_write=True, commit=False)
        host.db().commit()
        return len(rows)

    host.on("file.indexed", lambda rel_path, abs_path=None: index_file(rel_path, abs_path))
    host.on("file.metadata_changed",
            lambda rel_path, abs_path=None, fields=(): index_file(rel_path, abs_path))
    host.on("file.deleted", lambda rel_path: m.update_file(
        rel_path, table="metadata_index", remove=True, dont_write=True))
    host.on("file.renamed", lambda old_rel, new_rel: m.update_file(
        table="metadata_index", where=("rel_path=?", (old_rel,)), set={"rel_path": new_rel},
        dont_write=True))

    _reidx = {"running": False, "done": 0, "total": 0}

    def _reindex_all():
        _reidx.update(running=True, done=0)
        try:
            rels = [r[0] for r in host.db().execute(
                "SELECT rel_path FROM files WHERE COALESCE(media_kind,'image')='image'").fetchall()]
            _reidx["total"] = len(rels)
            for rel in rels:
                try:
                    index_file(rel)
                except Exception as e:
                    host.logger.warning(f"metadata index {rel}: {e}")
                _reidx["done"] += 1
        finally:
            _reidx["running"] = False

    def api_meta_reindex():
        if not _reidx["running"]:
            threading.Thread(target=_reindex_all, daemon=True).start()
        return jsonify({"success": True, **_reidx})
    host.add_route("/api/metadata/reindex", api_meta_reindex, methods=["POST"],
                   feature="metadata_tabs", level="write")
    host.add_route("/api/metadata/reindex/status", lambda: jsonify({"success": True, **_reidx}),
                   endpoint="meta_reindex_status", feature="metadata_tabs")

    def _meta_search(ns):
        def handler(token, value):
            # "<tag>" or "<tag>:<value>"; the value is the last segment so dc:creator survives
            parts = value.split(":")
            if len(parts) >= 2 and parts[-1] != "":
                tag, val = ":".join(parts[:-1]), parts[-1]
            else:
                tag, val = value.rstrip(":"), None
            if not tag:
                return "", []
            clause = "rel_path IN (SELECT rel_path FROM metadata_index WHERE tag=? COLLATE NOCASE"
            params = [tag]
            if ns:
                clause += " AND ns=?"; params.append(ns)
            if val is not None:
                clause += " AND value LIKE ? COLLATE NOCASE"; params.append(f"%{val}%")
            return clause + ")", params
        return handler
    host.register_search_type("meta:", _meta_search(None),
        help="meta:<tag>:<value> - any EXIF/IPTC/XMP field containing value; meta:<tag> = tag present. e.g. meta:Make:canon, meta:dc:creator:ann")
    host.register_search_type("exif:", _meta_search("exif"), help="exif:<tag>:<value> - EXIF only, e.g. exif:Model:R5")
    host.register_search_type("iptc:", _meta_search("iptc"), help="iptc:<tag>:<value> - IPTC only, e.g. iptc:Keywords:beach")
    host.register_search_type("xmp:", _meta_search("xmp"), help="xmp:<ns:tag>:<value> - XMP only, e.g. xmp:dc:creator:ann")
    host.provide_service("metadata_index", {"index_file": index_file, "reindex_all": _reindex_all})

    # date / time / time-zone editor (+ the metadata.set_date service)
    dates.register(host)
    _custom_fields(host, registry, host.get_service("metadata"), tr)

    host.logger.info("metadata module: features + tabs + read/schema/write + search types registered")

def _custom_fields(host, registry, dates_api, tr):
    """! @brief The `metadata` service (custom fields + the date helpers) and its HTTP API:
    GET /api/metadata/fields, POST /api/metadata/fields/read and /write."""
    m = host.core

    def _paths(target):
        """! @brief (update_file target, absolute path) for a rel or absolute path."""
        if os.path.isabs(target):
            return m.rel(target), target
        return target, host.safe_path(host.media_dir, target)

    def read(target, keys):
        """! @brief {key: value} of one file for exactly `keys` (see custom_fields.Registry.read).
        No permission check: a module reading for a user checks host.can itself, or uses
        the HTTP API."""
        _rel, fp = _paths(target)
        if not fp or not os.path.exists(fp):
            raise FileNotFoundError(target)
        return registry.read(fp, list(keys))["values"]

    def write(target, values, **kw):
        """! @brief Write {key: value} (None deletes) through update_file; returns its result
        plus "skipped" for keys that could not go into this file."""
        rel, fp = _paths(target)
        if not fp:
            raise FileNotFoundError(target)
        return registry.write(rel, fp, values, **kw)

    def _mod():
        """! @brief The id of the module making the current call."""
        return host._current_module

    api = SimpleNamespace(
        read=read, write=write,
        declare_field=lambda name, homes, **kw: registry.declare_field(
            name, homes, module_id=kw.pop("module_id", _mod()), **kw),
        declare_xmp_namespace=registry.declare_xmp_namespace,
        declare_exif_tag=registry.declare_exif_tag,
        declare_iptc_dataset=registry.declare_iptc_dataset,
        register_container=lambda name, **kw: registry.register_container(
            name, module_id=kw.pop("module_id", _mod()),
            register_writer=m.register_container_writer, **kw),
        catalog=registry.catalog, codecs=custom_fields.CODECS,
        png_text=SimpleNamespace(read=png_text.read_text, write=png_text.write_text,
                                 is_png=png_text.is_png),
        # the taken-date helpers (dates.py) keep their place on this service
        set_date=getattr(dates_api, "set_date", None), read_date=getattr(dates_api, "read_date", None),
        date_fields=getattr(dates_api, "date_fields", None),
        default_date_fields=getattr(dates_api, "default_date_fields", None),
        registry=registry,
        # the keyword contract (mwg-kw tree, flat keywords, other hierarchies): the
        # fallback home of every file, plus read_sidecar / write_sidecar for media modules
        keywords=keywords.Keywords(host),
    )
    host.provide_service("metadata", api)

    def _denied(keys, level):
        """! @brief The keys whose features the requester lacks `level` on."""
        return [k for k in keys if not all(host.can(f, level) for f in registry.features_for(k))]

    def api_fields_catalog():
        """! @brief GET the custom field catalog."""
        return jsonify({"success": True, **registry.catalog()})

    def api_fields_read():
        """! @brief POST: read custom fields of a file."""
        data = request.get_json(force=True, silent=True) or {}
        keys = data.get("fields") or data.get("keys") or []
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            return jsonify({"success": False, "error": tr("msg.fields_list")}), 400
        fp = host.safe_path(host.media_dir, data.get("filename") or "")
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": m.t("errors.file_not_found", None)}), 404
        denied = _denied(keys, "read")
        out = registry.read(fp, [k for k in keys if k not in denied])
        return jsonify({"success": True, "values": out["values"], "unknown": out["unknown"],
                        "denied": denied})

    def api_fields_write():
        """! @brief POST: write custom fields of a file."""
        data = request.get_json(force=True, silent=True) or {}
        values = data.get("values")
        if not isinstance(values, dict):
            return jsonify({"success": False, "error": tr("msg.values_object")}), 400
        g.cim_write = True  # the access policies check the path for writing
        rel = data.get("filename") or ""
        fp = host.safe_path(host.media_dir, rel)
        if not fp or not os.path.exists(fp):
            return jsonify({"success": False, "error": m.t("errors.file_not_found", None)}), 404
        denied = _denied(list(values), "write")
        if denied:
            return jsonify({"success": False, "error": tr("msg.fields_denied"),
                            "denied": denied}), 403
        try:
            out = registry.write(m.rel(fp), fp, values)
        except ValueError as e:
            return jsonify({"success": False, "error": str(e)}), 400
        m.audit("metadata_fields_write", f"{m.rel(fp)} {sorted(values)}")
        return jsonify({k: v for k, v in out.items() if k in ("success", "changed", "skipped", "error")}), \
            (200 if out.get("success") else 422)

    host.add_route("/api/metadata/fields", api_fields_catalog, endpoint="meta_fields_catalog")
    host.add_route("/api/metadata/fields/read", api_fields_read, methods=["POST"],
                   endpoint="meta_fields_read")
    host.add_route("/api/metadata/fields/write", api_fields_write, methods=["POST"],
                   endpoint="meta_fields_write")
