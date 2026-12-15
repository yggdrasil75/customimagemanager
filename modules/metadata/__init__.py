"""! @file
@brief The metadata module (core): EXIF / IPTC / XMP readers and writers, the
editors and their controls tabs, the meta.* permissions, the schema / read
endpoints and the metadata search index and the taken-date editor (dates.py).
MWG copies: whoever writes XMP dc:subject or dc:description (the tagging module, an
editor), the copies MWG names follow (mwg_sync), and so does a format's own home of a
property a module registers (register_native: a song's keyword slot). What a keyword
means is not this module's business.
Custom fields (custom_fields.py): any module reads and writes its own keys in
XMP / EXIF / IPTC / PNG text / a container it registers through the `metadata`
service. Writes go through core update_file.
Descriptions (description.py): the description contract and its dispatcher
(`metadata.description`): each file's description read and written in its home (the
MWG copies of a picture, a song's comment, a book's own field, a video's sidecar),
mirrored into files.description for search and listings.
The sidecar packet (sidecar.py): the one writer that rewrites a file's sidecar as a
whole (core update_file calls it), its registry of parts (regions, analysis, flag,
pose, anim_delays, page_count; a module may add its own, as the albums module does) and
the hooks modules plug into; also
read_metadata (core read_metadata is it). Published as `metadata.sidecar`.
"""

import os
import re
import threading
from types import SimpleNamespace

from flask import g, request, jsonify

from . import (exif_fields, iptc_fields, xmp_fields,
               exif_import, iptc_import, xmp_import, exif_export, xmp_export, mwg_sync)
from . import custom_fields, dates, description, mwg_fields, png_text, sidecar


def _kid(x):
    """! @brief An id as one catalog key segment ("dc:title" -> "dc_title")."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(x))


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

    def _display_dims(filepath):
        try:
            row = host.db().execute("SELECT width, height FROM files WHERE rel_path=?",
                                    (m.rel(filepath),)).fetchone()
            if row and row["width"] and row["height"]:
                return int(row["width"]), int(row["height"])
        except Exception:
            pass
        if not filepath or not os.path.isfile(filepath) or str(filepath).lower().endswith(".xmp"):
            return 0, 0
        img = m.read_image(filepath)
        return (int(img.shape[1]), int(img.shape[0])) if img is not None else (0, 0)
    # what legacy pixel regions are divided by (the boxes module settles oriented boxes in it)
    sidecar.set_dims_provider(_display_dims)

    registry = custom_fields.Registry(update_file=m.update_file, logger=host.logger)
    # masks with no region to hold them (segmentation while the boxes module is off); the
    # boxes module adopts them into regions. Serialized only: no box logic here.
    registry.declare_field("masks", ["xmp:cim:Masks"], codec="json", module_id=None,
                           description="Masks kept outside the regions while the boxes module is off.")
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

    def _tr_schema(std, schema):
        """! @brief A schema dict with its texts (group titles and descriptions, field notes
        and labels, enum value labels) looked up under "metadata.schema.<std>.<group>....",
        the English as the default: a translator adds only the keys they translate."""
        out = dict(schema)
        for lk, groups in schema.items():
            if not isinstance(groups, list):
                continue
            new_groups = []
            for grp in groups:
                grp = dict(grp)
                gk = f"schema.{std}.{_kid(grp.get('ns') or grp.get('name'))}"
                for k in ("title", "description"):
                    if grp.get(k):
                        grp[k] = m.t(f"metadata.{gk}.{k}", grp[k])
                fields = []
                for f in grp.get("fields") or []:
                    f = dict(f)
                    fk = f"{gk}.{_kid(f.get('name'))}"
                    for k in ("note", "label", "description"):
                        if f.get(k):
                            f[k] = m.t(f"metadata.{fk}.{k}", f[k])
                    if isinstance(f.get("values"), dict):
                        f["values"] = {v: m.t(f"metadata.{fk}.values.{_kid(v)}", lbl)
                                       for v, lbl in f["values"].items()}
                    fields.append(f)
                grp["fields"] = fields
                new_groups.append(grp)
            out[lk] = new_groups
        return out

    def _schema(fields_mod, std):
        return lambda: jsonify({"success": True, "schema": _tr_schema(std, fields_mod.schema_dict())})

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

    host.add_route("/api/exif/schema", _schema(exif_fields, "exif"), endpoint="meta_exif_schema", feature="meta.exif")
    host.add_route("/api/iptc/schema", _schema(iptc_fields, "iptc"), endpoint="meta_iptc_schema", feature="meta.iptc")
    host.add_route("/api/xmp/schema",  _schema(xmp_fields, "xmp"),  endpoint="meta_xmp_schema", feature="meta.xmp")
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
            adopt = host.get_service("metadata_adopt")
            for rel in rels:
                try:
                    if adopt is not None:   # older files: their legacy metadata into the sidecar
                        adopt(rel)
                    index_file(rel)
                except Exception as e:
                    host.logger.warning(f"metadata index {rel}: {e}")
                _reidx["done"] += 1
        finally:
            _reidx["running"] = False

    def api_meta_reindex():
        """! @brief Start the metadata re-index unless it runs already. @return {success, running, done, total}."""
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
    host.register_search_type("meta:", _meta_search(None), feature="metadata_tabs",
        help="meta:<tag>:<value> - any EXIF/IPTC/XMP field containing value; meta:<tag> = tag present. e.g. meta:Make:canon, meta:dc:creator:ann")
    host.register_search_type("exif:", _meta_search("exif"), feature="meta.exif", help="exif:<tag>:<value> - EXIF only, e.g. exif:Model:R5")
    host.register_search_type("iptc:", _meta_search("iptc"), feature="meta.iptc", help="iptc:<tag>:<value> - IPTC only, e.g. iptc:Keywords:beach")
    host.register_search_type("xmp:", _meta_search("xmp"), feature="meta.xmp", help="xmp:<ns:tag>:<value> - XMP only, e.g. xmp:dc:creator:ann")
    def index_fields(prefix="", limit=200):
        """! @brief The metadata fields files in the library carry (from the search index),
        most common first: [{"ns", "tag", "files"}]; `prefix` filters by tag name."""
        rows = host.db().execute(
            "SELECT ns, tag, COUNT(*) AS n FROM metadata_index WHERE tag LIKE ? COLLATE NOCASE "
            "GROUP BY ns, tag ORDER BY n DESC LIMIT ?", (f"{prefix}%", int(limit))).fetchall()
        return [{"ns": r["ns"], "tag": r["tag"], "files": r["n"]} for r in rows]
    host.provide_service("metadata_index", {"index_file": index_file, "reindex_all": _reindex_all,
                                            "fields": index_fields})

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
        An XMP property the file's sidecar doesn't hold yet (a song or book not adopted)
        is answered from its registered native home (register_native).
        No permission check: a module reading for a user checks host.can itself, or uses
        the HTTP API."""
        rel, fp = _paths(target)
        if not fp or not os.path.exists(fp):
            raise FileNotFoundError(target)
        keys = list(keys)
        vals = registry.read(fp, keys)["values"]
        side = None
        for n in natives:
            ref = "xmp:" + n.prop[4:].replace(".", ":", 1)
            if "xmp:*" not in keys and ref not in keys:
                continue
            if side is None:
                side = mwg_sync._read_sidecar(fp) or {}
            if n.prop in side:
                continue
            try:
                v = n.read(rel) if n.applies(rel) else None
            except Exception as e:
                host.logger.warning(f"metadata: {n.prop} of {rel}'s own home: {e}")
                v = None
            if v in (None, "", []):
                continue
            if isinstance(v, (list, tuple)):
                v = mwg_sync._dedupe(mwg_sync._as_list(vals.get(ref)) + [str(x) for x in v])
            vals[ref] = v
        return vals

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

    natives = []
    # the MWG keyword tree is written as struct paths: every property under it is writable
    xmp_export.declare_namespace(mwg_fields.MWG_KW_NS, mwg_fields.MWG_KW_URI, open=True)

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
        # a format's own home of an XMP property (a song's keyword slot is a copy of
        # dc:subject): adopted into the sidecar on index, kept in step on every change
        register_native=lambda prop, **kw: natives.append(_native(prop, **kw)),
        # every embedded block of a picture into a derived one (an upscale, a re-encode)
        copy_embedded=exif_export.copy_embedded,
        # the XMP packet text a file resolves to (its sidecar's, else the embedded one;
        # '' when none): what an exported copy embeds
        xmp_packet=lambda target: xmp_import.resolve_xmp(_paths(target)[1] or "")[2] or "",
        # a file's whole sidecar handed to another library, and taken in from one
        export_sidecar=lambda target, drop=(): _export_sidecar(host, target, drop),
        import_sidecar=lambda target, xml, keep=(): _import_sidecar(host, target, xml, keep),
        # the description dispatcher: read / write / append / clear through each file's
        # home, get / get_many from the mirror, read_sidecar / write_sidecar for media modules
        description=description.Descriptions(host, description.ImageDescription(host)),
        # the sidecar packet: its part registry and the regions / after-write hooks
        sidecar=sidecar.api(),
    )
    host.provide_service("metadata", api)
    _descriptions(host, api.description, natives)

    def _tr_skips(entries):
        """! @brief Skipped / unknown key entries with their reasons in the user's language."""
        out = []
        for e in entries or ():
            e = dict(e)
            code = e.get("code") or next((c for c, r in custom_fields.SKIP_REASONS.items()
                                          if r == e.get("reason")), None)
            if code:
                e["reason"] = m.t(f"metadata.msg.skip.{code}", e.get("reason"), **(e.get("params") or {}))
            out.append(e)
        return out

    def _denied(keys, level):
        """! @brief The keys whose features the requester lacks `level` on."""
        return [k for k in keys if not all(host.can(f, level) for f in registry.features_for(k))]

    def api_fields_catalog():
        """! @brief GET the custom field catalog, its labels in the request's language
        ("<module>.containers.<name>.label" / "<module>.fields_catalog.<name>.label")."""
        cat = registry.catalog()

        def tr_entry(e, family):
            ns = e.get("module_id") or "metadata"
            e = dict(e)
            for k in ("label", "description"):
                if e.get(k):
                    e[k] = m.t(f"{ns}.{family}.{_kid(e['name'])}.{k}", e[k])
            return e
        cat["containers"] = [tr_entry(c, "containers") for c in cat.get("containers") or []]
        cat["fields"] = [tr_entry(f, "fields_catalog") for f in cat.get("fields") or []]
        return jsonify({"success": True, **cat})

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
        return jsonify({"success": True, "values": out["values"], "unknown": _tr_skips(out["unknown"]),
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
        out["skipped"] = _tr_skips(out.get("skipped"))
        if out.get("error_code"):
            out["error"] = tr(f"msg.skip.{out['error_code']}")
        return jsonify({k: v for k, v in out.items() if k in ("success", "changed", "skipped", "error")}), \
            (200 if out.get("success") else 422)

    host.add_route("/api/metadata/fields", api_fields_catalog, endpoint="meta_fields_catalog")
    host.add_route("/api/metadata/fields/read", api_fields_read, methods=["POST"],
                   endpoint="meta_fields_read")
    host.add_route("/api/metadata/fields/write", api_fields_write, methods=["POST"],
                   endpoint="meta_fields_write")


def _native(prop, *, applies, read, write):
    """! @brief A native home of an XMP property (see register_native).
    @param prop     the XMP token ("Xmp.dc.subject").
    @param applies  fn(rel) -> bool: the files whose format has this home.
    @param read     fn(rel) -> the value there (a list for a bag), or None.
    @param write    fn(rel, value) -> {"success", ...}: put the property's value there."""
    return SimpleNamespace(prop=prop, applies=applies, read=read, write=write)


def _prop_changed(fields, token):
    """! @brief True when update_file change names include the XMP property `token`."""
    want = token[4:] if token.startswith("Xmp.") else token
    for f in fields or ():
        if f.startswith("xmp:"):
            k = f[4:]
            k = k[4:] if k.startswith("Xmp.") else k
            if k.replace(":", ".", 1) == want:
                return True
    return False


def _descriptions(host, desc, natives=()):
    """! @brief Wire the description dispatcher in: update_file's description field, the
    files.description mirror, the free-text search and the description of listing rows.
    @param host  the module host.
    @param desc  the description.Descriptions dispatcher."""
    def tr(key, **params):
        return host.core.t("metadata." + key, None, **params)

    def writer(rel, abs_path, fields, dont_write=False):
        """! @brief update_file(set={"description": ...}) for every kind without a writer
        of its own: through the file's description home."""
        if not abs_path or not (os.path.exists(abs_path) or os.path.exists(
                os.path.splitext(abs_path)[0] + ".xmp")):
            return None
        text = str(fields.get(description.FIELD) or "").strip()
        if dont_write:
            desc.mirror(rel, text)
            return {"file_written": False}
        if desc.writing():
            # a home wrote through update_file for a kind no writer takes: never back
            # into the dispatcher (it would pick the same home again)
            res = desc.image.write(rel, text)
            return ({"file_written": True} if res.get("success") else
                    {"success": False, "file_written": False, "error": res.get("error")})
        if desc.read(rel) == text:
            # the editor saves the description with every box edit: an unchanged one
            # rewrites nothing (an explicit metadata.description.write always does)
            if desc.get(rel) != text:
                desc.mirror(rel, text)
            return {"file_written": False, "unchanged": [description.FIELD]}
        res = desc.write(rel, text)
        if not res.get("success"):
            return {"success": False, "file_written": False,
                    "error": res.get("error") or host.core.t("errors.save_failed", None)}
        return {"file_written": True}
    host.register_metadata_writer("*", writer, fields=(description.FIELD,))

    def _dc_description(field):
        """! @brief True for an update_file change name of the sidecar's dc:description."""
        return field.startswith("xmp:") and field.split(":", 1)[1].replace(":", ".").endswith("dc.description")

    def on_changed(rel_path, abs_path=None, fields=()):
        """! @brief Keep the mirror (and the other copies) in step with a change made
        outside the dispatcher: a kind's own writer (fields "description"), or an editor
        writing one copy (EXIF ImageDescription, the sidecar's dc:description)."""
        if desc.writing():
            return
        fields = list(fields or ())
        try:
            _follow(rel_path, abs_path, fields)
        except Exception as e:
            host.logger.warning(f"metadata: copies of {rel_path}: {e}")
        try:
            copy = None
            # a picture's copies are this module's: one edited brings the others along
            # (other homes write their own copies; their sidecar edits only refresh)
            if desc.home(rel_path) is desc.image:
                if "exif:ImageDescription" in fields:
                    fp = abs_path or host.safe_path(host.media_dir, rel_path)
                    copy = mwg_sync.exif_description(fp) if fp else None   # '' : cleared
                elif any(_dc_description(f) for f in fields):
                    copy = desc.read_sidecar(rel_path)
            if copy is not None:
                desc.write(rel_path, copy)
            elif description.FIELD in fields or any(_dc_description(f) for f in fields):
                desc.refresh(rel_path)
        except Exception as e:
            host.logger.warning(f"description: mirror of {rel_path}: {e}")

    def _follow(rel_path, abs_path, fields):
        """! @brief A property with copies elsewhere was written (by any module, an editor):
        the copies follow, so no reader finds an old value. dc:subject's MWG copies (IPTC
        Keywords, XPKeywords, the embedded packet; ACDSee / PRISM / persons in the
        sidecar), and every registered native home of a written property."""
        props = {n.prop for n in natives} | {mwg_sync.XMP_SUBJECT}
        hit = [p for p in props if _prop_changed(fields, p)]
        if not hit:
            return
        fp = abs_path or host.safe_path(host.media_dir, rel_path)
        side = mwg_sync._read_sidecar(fp) if fp else None
        if side is None:
            return
        with desc.quiet():
            for prop in hit:
                val = side.get(prop)
                if prop == mwg_sync.XMP_SUBJECT:
                    kws = mwg_sync._as_list(val)
                    mwg_sync.sync_sidecar_copies(fp, kws, None)
                    if desc.image._mwg_sync_on():
                        mwg_sync.sync_embedded(fp, kws, None)
                    val = kws
                for n in natives:
                    if n.prop == prop and n.applies(rel_path):
                        res = n.write(rel_path, mwg_sync._plain(val) if val is not None else None) or {}
                        if res.get("success") is False:
                            host.logger.warning(f"metadata: {prop} into {rel_path}'s own home: {res.get('error')}")

    adopt = _legacy_adopter(host, desc, natives)

    def on_indexed(rel_path, abs_path=None):
        """! @brief A file entered (or re-entered) the library: its legacy metadata goes
        into the sidecar, then the description mirror follows."""
        try:
            adopt(rel_path, abs_path)
        except Exception as e:
            host.logger.warning(f"metadata: adopting the legacy metadata of {rel_path}: {e}")
        desc.refresh(rel_path, adopt=True)
    host.on("file.indexed", on_indexed)

    # a rebuilt sidecar gets the description the mirror last held, then what the file
    # carries is adopted again; album names no module owns (albums off) are salvaged from
    # the old sidecar's text and carried over
    def on_sidecar_rebuild(rel_path):
        held = desc.get(rel_path)
        fp = host.safe_path(host.media_dir, rel_path)
        names = []
        if fp and sidecar.part("albums") is None:
            try:
                with open(sidecar.sidecar_path(fp), encoding="utf-8", errors="replace") as f:
                    names = mwg_fields.salvage_collection_names(f.read())
            except OSError:
                names = []

        def restore():
            if names and sidecar.part("albums") is None and \
                    sidecar.write(fp, {}, carry=sidecar.collections_xml(names)) is None:
                return {"success": False, "error": tr("errors.albums_write_failed")}
            out = desc.write(rel_path, held) if held else {"success": True}
            adopt(rel_path)
            return out
        return restore
    host.on("sidecar.rebuild", on_sidecar_rebuild)
    host.provide_service("metadata_adopt", adopt)
    host.on("file.metadata_changed", on_changed)

    host.register_text_match(lambda text: ("description LIKE ?", [f"%{text}%"]))

    def enricher(db, rels):
        """! @brief Every listed file's description, from the mirror (a file not indexed
        yet is read, when only a few are asked for)."""
        got = desc.get_many(rels)
        missing = [r for r in rels if r not in got]
        if len(missing) <= 4:
            for r in missing:
                got[r] = desc.read(r)
        return {r: {description.FIELD: t} for r, t in got.items()}
    host.register_file_enricher(enricher)

    # the core's annot.description permission: the dispatcher's operations, run as the requester
    def _check(rel, write):
        if not host.check_path(desc._rel(rel), write=write):
            raise PermissionError(tr("errors.no_write_access" if write else "errors.no_read_access", rel=rel))

    def _action(fn, write):
        def act(rel, *a, **kw):
            _check(rel, write)
            return fn(rel, *a, **kw)
        act.__name__ = fn.__name__
        return act

    file_param = {"type": "string", "description": "the file's rel path"}
    text_param = {"type": "string", "description": "the text ('' clears)"}
    host.add_feature_actions("annot.description", {
        "get": {"fn": _action(desc.read, False), "level": "read",
                "description": "A file's description, read from the file.",
                "params": {"type": "object", "properties": {"rel": file_param}, "required": ["rel"]}},
        "write": {"fn": _action(desc.write, True), "description": "Set a file's description ('' clears).",
                  "params": {"type": "object", "properties": {"rel": file_param, "text": text_param},
                             "required": ["rel", "text"]}},
        "append": {"fn": _action(desc.append, True),
                   "description": "Add a paragraph to a file's description (skipped when already there).",
                   "params": {"type": "object", "properties": {"rel": file_param, "text": text_param},
                              "required": ["rel", "text"]}},
        "clear": {"fn": _action(desc.clear, True), "description": "Remove a file's description.",
                  "params": {"type": "object", "properties": {"rel": file_param}, "required": ["rel"]}},
    })


## @property LEGACY_KEY
# This module's key in a file's Xmp.cim.Data: {"legacy": the legacy values last adopted}.
LEGACY_KEY = "metadata"


def _legacy_adopter(host, desc, natives=()):
    """! @brief fn(rel, abs_path=None) -> the sidecar patch written: pulls a picture's
    legacy metadata (the embedded XMP packet, IPTC, the MWG EXIF text fields, the
    Windows XP fields) and any file's native homes of a property (register_native: a
    song's keyword slot) into its XMP sidecar (mwg_sync, "adopting legacy metadata").
    The media file itself is never written."""
    m = host.core

    def adopt(rel, abs_path=None):
        fp = abs_path or host.safe_path(host.media_dir, rel)
        if not fp or not os.path.isfile(fp):
            return {}
        picture = desc.home(rel) is desc.image          # songs, books, videos: their own homes
        before = mwg_sync._read_sidecar(fp)
        packet = mwg_sync.embedded_packet(fp) if picture else ""
        new = mwg_sync.legacy_values(fp) if picture else {}
        for n in natives:                                # a format's own copy of a property
            try:
                if not n.applies(rel):
                    continue
                v = n.read(rel)
            except Exception as e:
                host.logger.warning(f"metadata: {n.prop} of {rel}'s own home: {e}")
                continue
            if v in (None, "", []):
                continue
            if isinstance(v, (list, tuple)):
                new[n.prop] = mwg_sync._dedupe(mwg_sync._as_list(new.get(n.prop)) + [str(x) for x in v])
            else:
                new.setdefault(n.prop, v)
        if before is None and not packet and not new:
            return {}                                  # nothing legacy: no sidecar for it
        with desc.quiet():
            if packet:
                mwg_sync.merge_packet(fp, packet)
            if not os.path.exists(mwg_sync.sidecar_path(fp)):
                made = host.update_file(rel, force=True)
                if not made.get("success"):
                    return {}
            now = mwg_sync._read_sidecar(fp) or {}
            data = m.file_data(rel, LEGACY_KEY) or {}
            # a token the schema can't write (none from exiv2's tables) would be skipped
            new = {t: v for t, v in new.items() if xmp_export._normalize_token(t)}
            old = data.get("legacy") if isinstance(data, dict) else None
            patch = mwg_sync.plan_adoption(before or {}, now, old, new)
            if patch:
                res = host.update_file(rel, xmp=patch)
                if not res.get("success"):
                    host.logger.warning(f"metadata: legacy adoption of {rel}: {res.get('error')}")
                    return {}
            if old != new and (new or old is not None):     # no record for a file without any
                m.set_file_data(rel, LEGACY_KEY, {**(data if isinstance(data, dict) else {}),
                                                  "legacy": new})
        return patch
    return adopt


def _export_sidecar(host, target, drop=()):
    """! @brief A file's whole XMP sidecar as text, all of it but the top-level
    properties `drop` ("Xmp.ns.Prop" / "Xmp.ns.*"); '' when it has none or it can't be
    read. Nothing in it is interpreted: whatever modules keep there travels along."""
    fp = target if os.path.isabs(str(target)) else host.safe_path(host.media_dir, target)
    side = mwg_sync.sidecar_path(fp) if fp else None
    if not side or not os.path.isfile(side):
        return ""
    try:
        with open(side, encoding="utf-8") as f:
            text = f.read()
        return xmp_export.strip_properties(text, drop) if drop else text
    except (OSError, ValueError, xmp_export.ET.ParseError) as e:
        host.logger.warning(f"metadata: export of the sidecar of {target}: {e}")
        return ""


def _import_sidecar(host, target, xml, keep=()):
    """! @brief Take a sidecar from elsewhere as this file's, exactly, except the top-level
    properties `keep` ("Xmp.ns.Prop" / "Xmp.ns.*"), which stay as this library has them
    (its albums, its module data, the file's identity). Then the file is indexed again,
    so every module reads what it holds. @return {"success", "error"?}."""
    fp = host.safe_path(host.media_dir, target)
    if not fp or not os.path.exists(fp):
        return {"success": False, "error": host.core.t("errors.file_not_found", None)}
    side = mwg_sync.sidecar_path(fp)
    try:
        text = str(xml or "")
        xmp_export.strip_properties(text, ())                # it parses: else refused
        if keep and os.path.isfile(side):
            with open(side, encoding="utf-8") as f:
                text = xmp_export.overlay_properties(text, f.read(), keep)
        elif keep:
            text = xmp_export.strip_properties(text, keep)
        if os.path.isfile(side):
            xmp_export.repair_sidecar(side, backup_unrepairable=True)
        sidecar.write_atomic(side, text)
    except (OSError, ValueError, xmp_export.ET.ParseError) as e:
        return {"success": False, "error": host.core.t("errors.failed_with", None, error=str(e))}
    host.core.index_file(host.core.rel(fp), force=True)
    return {"success": True}
