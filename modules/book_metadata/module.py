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
  - the format's subject / keyword slot (OPF dc:subject, PDF Keywords, FB2 / DOCX
    keywords, HTML meta keywords, ComicInfo Tags) as the native home of XMP
    dc:subject (metadata register_native);
  - the description contract (service `.description`): the book's own description
    field, read and written through the format (the sidecar for formats without one).

It knows nothing about a books library: the books module plugs its shelf in through
the service's field_source / on_written / claim hooks.
"""
from types import SimpleNamespace

from . import book_meta_read as bmr
from . import book_meta_write as bmw
from . import service as svc

MANIFEST = {
    "id":          "book_metadata",
    "name":        "Book metadata",
    "version":     "1.2.1",
    "description": "Reads and writes a book file's own metadata (EPUB, PDF, FB2, DOCX, "
                   "HTML, ComicInfo, XMP sidecar), its keywords and its description.",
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


def description_home(books):
    """! @brief The description contract for books: the format's own description field.
    @param books  the service.BookMetadata object.
    @return SimpleNamespace(applies, read, write)."""

    def read(rel):
        """! @brief The book's description ('' when none or unreadable)."""
        try:
            return str((books.read(rel, covers=False) or {}).get("description") or "").strip()
        except Exception:
            return ""

    def write(rel, text):
        """! @brief Set ('' clears) the description in the book (else its sidecar).
        @return update_file's result."""
        return books.write(rel, {"description": str(text or "").strip()})

    return SimpleNamespace(applies=books.applies, read=read, write=write)


def register(host):
    """! @brief Publish the `book_metadata` service and the "book" kind's metadata writer."""
    bmr.bind_comicinfo(lambda: host.get_service("comicinfo"))
    bmr.bind_xmp_reader(_xmp_reader(host))
    books = svc.BookMetadata(host)

    def slot_read(rel):
        """! @brief The book's own subject / keyword list (None for a format without one)."""
        key = svc.slot(books.fmt(rel))
        return list((books.read(rel, covers=False) or {}).get(key) or []) if key else None

    def slot_write(rel, value):
        """! @brief The book's subject / keyword list set to `value` (through the book writer)."""
        fmt = books.fmt(rel)
        names = svc.dedupe(value or [])
        if svc.slot(fmt) is None or slot_read(rel) == names:
            return {"success": True, "changed": []}
        return host.update_file(rel, set=svc.slot_patch(fmt, names))

    md = host.get_service("metadata")
    if md is not None and hasattr(md, "register_native"):
        md.register_native("Xmp.dc.subject", applies=books.applies, read=slot_read, write=slot_write)
    host.provide_service("book_metadata", SimpleNamespace(
        # reading / writing the file's own metadata
        read=books.read, embedded=books.embedded, write=books.write, fmt=books.fmt,
        fmt_of=bmr.fmt_of, applies=books.applies, empty_meta=bmr.empty_meta,
        fields=svc.META_KEYS, file_fields=svc.file_fields,
        # covers in the format's own slot
        write_cover=bmw.write_cover, replace_generated_cover=bmw.replace_generated_cover,
        cover_fmts=bmw.COVER_FMTS, cover_name=bmw.COVER_NAME, set_cover=bmw.set_cover,
        own_cover=bmr.own_cover,
        # hooks for a module that keeps its own copy (the books shelf)
        field_source=books.field_source, on_written=books.on_written, claim=books.claim,
        # the format's subject slot (the native home of dc:subject)
        keyword_slot=SimpleNamespace(read=slot_read, write=slot_write),
        # the description contract
        description=description_home(books),
    ))
    host.register_metadata_writer("book", books.writer, fields=svc.META_KEYS, claims=books.claims)
    host.logger.info("book_metadata module: service + book writer registered")
