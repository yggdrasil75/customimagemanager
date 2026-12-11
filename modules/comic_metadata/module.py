"""! @file
@brief Comic metadata module - the formats a comic's own metadata is kept in, shared
through the `comic_metadata` service, and the keyword contract for folder comics.
======================================================================
This module owns (format only; the comics library, its table, editor and reader stay
in the comics module):
  - ComicInfo.xml inside comic archives: read / write (comicinfo.py), also published
    as the `comicinfo` service book_metadata writes an archive's metadata through;
  - comic.json, a folder comic's metadata file: load / write, page order, cover
    (comic_json.py);
  - `keywords`: the keyword home of a folder comic's cover page, which also reads the
    legacy "tags" of older comic.json files (keywords.py).

Service `host.get_service("comic_metadata")` (a SimpleNamespace):
    comicinfo.read(abs, fmt) / write(abs, fmt, patch) / read_bytes(abs, fmt) /
        can_write(fmt) / schema() / parse(xml_bytes) / build(values, existing=None)
    comic_json.path(folder) / load(folder) / write(folder, data) / auto_pages(folder) /
        ordered_pages(folder, data=None) / cover(folder, data=None) / comic_folder_of(rel)
    keywords.applies(rel) / .read(rel) / .write(rel, tree=, keywords=, hierarchies=)
"""
from types import SimpleNamespace

from . import comic_json, comicinfo, keywords

MANIFEST = {
    "id":          "comic_metadata",
    "name":        "Comic metadata",
    "version":     "1.0.0",
    "description": "Comic metadata: ComicInfo.xml in comic archives, a folder comic's "
                   "comic.json, and the keywords of folder comics.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "assets":      [],
}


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
        keywords=keywords.make(host),
    )


def register(host):
    """! @brief Bind the format helpers and publish the services."""
    comic_json.bind(host)
    comicinfo.bind_encoding(lambda: host.get_service("encoding"))
    host.provide_service("comic_metadata", make_service(host))
    # ComicInfo.xml for other modules (book_metadata writes an archive's metadata here)
    host.provide_service("comicinfo", {"can_write": comicinfo.can_write, "write": comicinfo.write,
                                       "read_bytes": comicinfo._read_xml_bytes,
                                       "read": comicinfo.read})
    host.logger.info("comic_metadata module: comic_metadata + comicinfo services registered")
