"""! @file
@brief Book metadata module: a book file's own metadata, read and written in its format.

Moved out of the books module so the format plumbing stands apart from the library:

  - book_meta_read.py   reads EPUB OPF, PDF Info + XMP, FB2, MOBI EXTH, DOCX core
                        properties, HTML <head>, ComicInfo.xml (through the comics
                        module's "comicinfo" service when it is on), a calibre
                        metadata.opf beside the book and the XMP sidecar;
  - book_meta_write.py  writes the same homes (and a format's cover slot);
  - service.py          the `book_metadata` service and the "book" kind's writer for
                        core update_file(set=...);
  - keywords.py         the keyword contract (service `.keywords`).

It knows nothing about a books library: the books module plugs its shelf in through
the service's field_source / on_written / claim hooks.
"""
from types import SimpleNamespace

from . import book_meta_read as bmr
from . import book_meta_write as bmw
from . import keywords as kw
from . import service as svc

MANIFEST = {
    "id":          "book_metadata",
    "name":        "Book metadata",
    "version":     "1.0.0",
    "description": "Reads and writes a book file's own metadata (EPUB, PDF, FB2, DOCX, "
                   "HTML, ComicInfo, XMP sidecar) and its keywords.",
    "core":        False,
    "requires":    [],
    "pip":         [],
    "pip_optional": ["pymupdf:pymupdf|pymupdf:fitz"],   # PDF Info / XMP; the rest need none
    "assets":      [],
}


def _xmp_reader(host):
    """! @brief fn(sidecar_path) -> raw XMP dict, through the core exiv2 service."""
    def read(path):
        ex = host.get_service("exiv2")
        if not ex:
            return {}
        with ex["open"](path) as img:
            return img.read_xmp() or {}
    return read


def register(host):
    """! @brief Publish the `book_metadata` service and the "book" kind's metadata writer."""
    bmr.bind_comicinfo(lambda: host.get_service("comicinfo"))
    bmr.bind_xmp_reader(_xmp_reader(host))
    books = svc.BookMetadata(host)
    keywords = kw.BookKeywords(host, books)
    host.provide_service("book_metadata", SimpleNamespace(
        # reading / writing the file's own metadata
        read=books.read, embedded=books.embedded, write=books.write, fmt=books.fmt,
        fmt_of=bmr.fmt_of, applies=books.applies, empty_meta=bmr.empty_meta,
        fields=svc.META_KEYS, file_fields=svc.file_fields,
        # covers in the format's own slot
        write_cover=bmw.write_cover, replace_generated_cover=bmw.replace_generated_cover,
        cover_fmts=bmw.COVER_FMTS, cover_name=bmw.COVER_NAME,
        # hooks for a module that keeps its own copy (the books shelf)
        field_source=books.field_source, on_written=books.on_written, claim=books.claim,
        # the keyword contract
        keywords=keywords,
    ))
    host.register_metadata_writer("book", books.writer, fields=svc.META_KEYS, claims=books.claims)
    host.logger.info("book_metadata module: service + book writer registered")
