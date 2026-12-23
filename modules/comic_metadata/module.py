"""! @file
@brief Comic metadata module - the formats a comic's own metadata is kept in, shared
through the `comic_metadata` service.
======================================================================
This module owns (format only; the comics library, its table, editor and reader stay
in the comics module):
  - ComicInfo.xml inside comic archives: read / write (comicinfo.py), also published
    as the `comicinfo` service book_metadata writes an archive's metadata through;
  - comic.json, a folder comic's metadata file: load / write, page order, cover
    (comic_json.py);
  - the legacy "tags" list of older comic.json files, as the native home of the cover
    page's XMP dc:subject (metadata register_native): adopted, then retired on the
    first write.

Service `host.get_service("comic_metadata")` (a SimpleNamespace):
    comicinfo.read(abs, fmt) / write(abs, fmt, patch) / read_bytes(abs, fmt) /
        can_write(fmt) / schema() / parse(xml_bytes) / build(values, existing=None)
    comic_json.path(folder) / load(folder) / write(folder, data) / auto_pages(folder) /
        ordered_pages(folder, data=None) / cover(folder, data=None) / comic_folder_of(rel)
"""
import os
from types import SimpleNamespace

from . import comic_json, comicinfo

MANIFEST = {
    "id":          "comic_metadata",
    "name":        "Comic metadata",
    "version":     "1.0.1",
    "description": "Comic metadata: ComicInfo.xml in comic archives and a folder comic's "
                   "comic.json.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "assets":      [],
}


def has_legacy_tags(rel):
    """! @brief True for the cover page of a folder comic whose comic.json still has legacy tags."""
    _folder, data = comic_json.comic_folder_of(rel)
    return data is not None and comic_json.LEGACY_KEY in data


def make_service(host):
    """! @brief The `comic_metadata` service object.
    @param host  the module host."""
    return SimpleNamespace(
        comicinfo=SimpleNamespace(
            read=comicinfo.read, write=comicinfo.write, read_bytes=comicinfo._read_xml_bytes,
            can_write=comicinfo.can_write, schema=comicinfo.schema_dict,
            parse=comicinfo.parse, build=comicinfo.build),
        comic_json=SimpleNamespace(
            NAME=comic_json.NAME, path=comic_json.path, load=comic_json.load,
            write=comic_json.write, auto_pages=comic_json.auto_pages,
            ordered_pages=comic_json.ordered_pages, cover=comic_json.cover,
            comic_folder_of=comic_json.comic_folder_of),
    )


def register(host):
    """! @brief Bind the format helpers and publish the services."""
    comic_json.bind(host)
    comicinfo.bind_encoding(lambda: host.get_service("encoding"))
    host.provide_service("comic_metadata", make_service(host))

    def _rel(target):
        t = str(target or "")
        return host.core.rel(t) if os.path.isabs(t) else t

    def legacy_read(rel):
        _folder, data = comic_json.comic_folder_of(_rel(rel))
        return comic_json.legacy_tags(data) or None

    md = host.get_service("metadata")
    if md is not None and hasattr(md, "register_native"):
        md.register_native(
            "Xmp.dc.subject",
            applies=lambda rel: has_legacy_tags(_rel(rel)),
            read=legacy_read, write=lambda rel, _value: comic_json.retire_legacy_tags(_rel(rel)))
    # ComicInfo.xml for other modules (book_metadata writes an archive's metadata here)
    host.provide_service("comicinfo", {"can_write": comicinfo.can_write, "write": comicinfo.write,
                                       "read_bytes": comicinfo._read_xml_bytes,
                                       "read": comicinfo.read})
    host.logger.info("comic_metadata module: comic_metadata + comicinfo services registered")
