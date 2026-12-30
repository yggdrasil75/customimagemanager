"""! @file
@brief Books module - ebook/comic library: reader, shelf, search.
======================================================================
book_routes.py was already a hand-wired register(app, ctx) module (the
comment in manager even said so); this wraps it as a real module. It:
  - registers the Books LEFT TAB (books_pane) via registerLeftTab,
  - contributes the reader + triage modal as app modals, the shelf as the
    left-pane content, and the book controls as a controls-pane partial,
  - serves books.js + reader.js as assets,
  - registers the 'books' auth feature (read=view, write=delete),
  - calls book_routes.register(app, ctx) with a ctx built from the host,
  - subscribes to core events (library.reconcile, upload.duplicate_check,
    upload.stored, file.renamed) so the shelf tracks the library without
    core knowing books exist.

book_index.py is now part of this module (modules/books/book_index.py) and
aliased as `book_index` via modules/__init__.py for upload.py / media_types.py
/ comic_pages.py compatibility.

A book file's own metadata (format read / write, the book kind's update_file
writer, covers in the format's slot, keywords) is the book_metadata module's;
this module plugs its shelf into that service (field_source / on_written / claim).
A book's tags are the tagging module's (the book editor draws its tag box; the shelf
search asks its files_with); the books table's old `tags` column is no longer used.
"""

import logging

from . import book_genres
from . import book_id
from . import book_routes
from . import book_index as bi
import common

MANIFEST = {
    "id":          "books",
    "name":        "Books",
    "version":     "1.1.6",
    "description": "Ebook / comic library: reader, shelf, passage search, "
                   "triage. Adds the Books tab.",
    "core":        False,
    "requires":    ["book_metadata"],
    "after":       ["embedding", "ocr", "tagging"],
    "pip":         [],  # per format: PDF, RTF; EPUB / DOCX / CBZ / text need none
    "pip_optional": ["pymupdf:pymupdf|pymupdf:fitz", "striprtf"],
    "assets":      ["books.js", "reader.js", "reader.css"],
}


def register(host):
    bi.bind_media(host.media)
    bi.bind_book_metadata(lambda: host.get_service("book_metadata"))
    bi.bind_encoding(lambda: host.get_service("encoding"))
    # Teach core what a "book" is. Without this the app is a pure image gallery
    # that never sees an epub/cbz. The ext lists + mime map live with the module.
    _BOOK_MIME = {
        '.epub': 'application/epub+zip', '.pdf': 'application/pdf',
        '.mobi': 'application/x-mobipocket-ebook',
        '.azw': 'application/vnd.amazon.ebook', '.azw3': 'application/vnd.amazon.ebook',
        '.kf8': 'application/vnd.amazon.ebook', '.kfx': 'application/vnd.amazon.ebook',
        '.fb2': 'application/x-fictionbook+xml', '.lit': 'application/x-ms-reader',
        '.chm': 'application/vnd.ms-htmlhelp', '.lrf': 'application/x-sony-bbeb',
        '.lrx': 'application/x-sony-bbeb', '.rtf': 'application/rtf',
        '.txt': 'text/plain; charset=utf-8', '.html': 'text/html; charset=utf-8',
    }
    def _tier_hint(rels):
        """! @brief {rel: {"view_bytes": size / pages}} of the shelved books among `rels`
        (comic archives are the comics module's): a text book is a few KB a page and goes
        to faster storage than a scanned one. A book with no page count yet (its text not
        extracted) gets no hint and is placed by its size."""
        out = {}
        for i in range(0, len(rels), 500):
            part = rels[i:i + 500]
            for r in host.db().execute(
                    "SELECT rel_path, size, page_count FROM books WHERE COALESCE(kind, '') != 'comic' "
                    "AND page_count > 0 AND size > 0 AND rel_path IN (%s)" % ",".join("?" * len(part)),
                    part):
                out[r["rel_path"]] = {"view_bytes": r["size"] / r["page_count"]}
        return out

    # Comic archives (cbz/cbr/cb7...) are books too, but the comics module owns
    # them: it extends this kind with its extensions and page renderer.
    host.register_media_type(
        "book", exts=bi.BOOK_EXTS - bi.COMIC_ARCHIVE_EXTS,
        unambiguous_exts=bi.UNAMBIGUOUS_BOOK_EXTS - bi.COMIC_ARCHIVE_EXTS,
        uploadable_exts=bi.UPLOADABLE_BOOK_EXTS - bi.COMIC_ARCHIVE_EXTS, mime_map=_BOOK_MIME,
        identify=book_id.identify,  # what a file's bytes are, for checking its name
        tier_hint=_tier_hint)       # bytes per page, for the storage tiers
    # calibre's metadata.opf is uploaded with its book folder and kept beside the book,
    # as it is (never converted): it fills in what the book file doesn't say
    host.extend_media_type("book", exts=(".opf",), unambiguous_exts=(), uploadable_exts=(".opf",),
                           group="sidecar")
    # what the reader opens itself, without calibre: Settings > Media's "convert
    # only what the reader can't open" keeps these as uploaded
    host.extend_media_type("book", exts=(".epub", ".docx", ".fb2", ".pdf", ".txt", ".htm", ".html")
                           + ((".rtf",) if bi._HAVE_STRIPRTF else ()),
                           unambiguous_exts=(), uploadable_exts=(), group="reader")

    # Auth feature: read = browse the shelf/read, write = delete/triage.
    host.register_feature("tab.books", "Books tab (read=view, write=delete)",
                          section="gallery_tabs", section_label="Gallery tabs",
                          default="read", role_defaults={"viewer": "read"})

    # Front-end: assets + templates. The reader + triage are top-level modals;
    # the shelf pane and book controls are their own partials (server-rendered).
    host.register_library_section("books", label="Books", kinds={"book", "image"},
                                  sidecars={".opf", ".nfo"}, gallery="module", gallery_default=True)
    host.register_storage(".bookcache", "copies")
    host.add_asset("books.js")
    host.add_asset("reader.js")
    host.add_asset("reader.css", kind="css")
    host.register_centre_pane("book_reader.html")     # swaps in for the image viewer (media mode 'book')
    host.register_app_modal("book_triage_modal.html")
    host.register_left_pane("books_pane.html", tab_id="books", label="Books", feature="tab.books")
    host.register_controls_pane("book", "book_controls.html", label="Book", kinds=("book",))
    host.register_controls_pane("book_fmt", "book_format.html", label="Format",
                                kinds=("book",))   # the file's own metadata, read-only

    # The Books LEFT TAB is registered from books.js via window.registerLeftTab
    # (the tab bar is a front-end extension area), so the button + onShow live
    # with the module's JS, not a Python slot.

    ## @brief Wire the actual routes via the existing register(app, ctx). ctx is built
    # from the host + a couple of core helpers reached lazily.
    # Embedding functions come from the embedding module's service, reached
    # lazily like comic_pages: it may register after books, or be disabled,
    # and either way the Books tab must still open (search just reads not-ready).
    def _emb(key, default):
        return (host.get_service("embedding") or {}).get(key) or default
    core = host.core

    def _ocr():
        """! @brief The OCR module's run(bgr) while its picked model can run, else None."""
        run = (host.get_service("ocr") or {}).get("run")
        picked = host.broker.provider_for("ocr") if run else None
        try:
            return run if picked is not None and picked.available() else None
        except Exception:
            return None

    book_routes.register(host, {
        "db":            host.db,
        "update_file":   host.update_file,
        "delete_file":   core.delete_file,
        "media_dir":     host.media_dir,
        "safe_path":     host.safe_path,
        "logger":        host.logger,
        "media":         host.media,
        "folder_scope_clause": core.folder_scope_clause,
        "table_exists":  common.table_exists,
        "norm_date_literal": common.norm_date_literal,
        "embed_text":    lambda text: _emb("embed_doc", lambda t: None)(text),
        "embed_query":   lambda text: _emb("embed_query", lambda t: None)(text),
        "embed_enabled": lambda: bool(_emb("text_doc_enabled", lambda: False)()),
        "embed_available": lambda: bool(_emb("text_doc_available", lambda: False)()),
        "embed_tag":     lambda: _emb("text_space", lambda: "")(),
        "embed_space":   lambda: _emb("peek_space", lambda cap: "")("embed.text"),
        "comic_pages":   lambda: host.get_service("comic_pages"),   # comics module, or None
        "ocr_fn":        _ocr,
        "panel_fn":      lambda bgr: host.request_model("detect.panels")(bgr),
        "tagging":       lambda: host.get_service("tagging"),       # a book's tags, or None
        # a book entering the library: its own metadata (subjects, ...) into its sidecar
        "adopt":         lambda: host.get_service("metadata_adopt"),
        "current_user":  host.current_user,
        "thread_manager": host.thread_manager,
        "files_clause":  host.files_clause,     # access policies (ownership): listings
        "check_path":    host.check_path,       # and per-book routes see only what's allowed
        "generate_covers": lambda: str(host.config.get("books_generate_covers", True)).strip().lower()
                           not in ("0", "false", "no", "off", ""),
    })
    def _covers_turned_on(new, old):
        """! @brief Turned on: books already on the shelf without a cover get one now."""
        if new and not old:
            host.thread_manager.start("book_covers", _backfill_safe, priority=9)

    def _backfill_safe():
        try:
            n = book_routes.backfill_all()
            if n:
                logging.getLogger("books").info(f"books: gave {n} existing book(s) a cover")
        except Exception as e:
            logging.getLogger("books").warning(f"books: cover backfill: {e}")
    # genres regrouped on the book genre tree (genre:Fantasy|High Fantasy tags)
    book_genres.register(host, tr=lambda key, **p: host.core.t("books." + key, None, **p))
    host.add_config_key("books_generate_covers", default=True, on_change=_covers_turned_on,
                        validate=lambda v: str(v).strip().lower() not in ("0", "false", "no", "off", ""))
    host.add_settings_field(key="books_generate_covers", label="Make covers for books without one",
                            kind="toggle", pane="media", section="book",
                            help="Title and author on a plain cover, written into the book's own "
                                 "cover slot (EPUB, FB2, DOCX). PDFs and comics use their first page.")

    # Archive / PDF page access for the comics module (cbz/cbr/cb7 pages).
    # Metadata writes for other modules (metasrc applies lookups through it).
    # index_one: a module that writes or grows a book/comic archive in place
    # (webcomic downloads) puts it on the shelf / refreshes its page count.
    # content / tag_vocabulary: what a tool in the book areas (book_tools,
    # book_tag_tools, book_description_tools) reads of the open book - the vlm
    # module's AI tag / describe buttons do; books itself runs no models.
    host.provide_service("books", {"update_meta": book_routes.update_meta,
                                   "cover_state": book_routes.cover_state,
                                   "set_cover": book_routes.set_cover,
                                   "index_one": book_routes.index_one,
                                   "content": book_routes.book_content,
                                   "tag_vocabulary": book_routes.tag_vocabulary})
    # The book kind's metadata writer is book_metadata's; the shelf gives it the books
    # row to merge an edit onto, mirrors what was written back into the row, and claims
    # the files only the shelf knows are books (a .txt / .pdf shelved as one).
    bm = host.get_service("book_metadata")
    bm.field_source(book_routes.book_fields)
    bm.on_written(book_routes.mirror_written)
    bm.claim(lambda rel: host.db().execute("SELECT 1 FROM books WHERE rel_path=?",
                                           (rel,)).fetchone() is not None)
    host.provide_service("book_archive", {"comic_page_bytes": bi.comic_page_bytes,
                                          "comic_page_names": bi.comic_page_names,
                                          "render_pdf_page": bi.render_pdf_page})

    # Search: book and comic tiles in the gallery (the core puts them in its order).
    host.register_search_provider(book_routes.query_books, feature="tab.books")
    # Settings -> Models -> Text embedding -> "Run in background": book passages for
    # passage search, as the image / audio embeddings fill their own spaces
    host.add_background_sweep("embed.text", book_routes.sweep_pending, book_routes.sweep_run,
                              progress=book_routes.sweep_progress)
    # the comics table is the comics module's: no comic tiles while it is off
    host.register_search_provider(lambda text, folder, structured=None: book_routes.query_comics(
        text, folder, structured) if core.module_loaded("comics") else [])
    # how front ends draw and open these listing entries: a book is a 2:3 cover the viewer
    # opens, a comic folder opens as a folder of pages
    host.add_entry_kind("book", label="book", aspect=(2, 3), opens="viewer")
    host.add_entry_kind("comic", label="comic", opens="folder")
    # A shelved book draws its own tile (query_books). Its files row (a library sync
    # indexes every library kind, a book as a 0x0 stub) must not draw a second,
    # broken image tile beside it.
    host.register_gallery_filter("rel_path NOT IN (SELECT rel_path FROM books)")

    # Core events: the library scan, uploads and renames don't know about
    # books; they emit, and this module keeps the shelf in step.
    mt = host.media
    host.on("library.reconcile", lambda: book_routes.reconcile())
    host.on("upload.duplicate_check",
            lambda sha, filename: book_routes.sha_exists(sha) if mt.is_book(filename) else None)
    host.on("upload.stored",
            lambda rel_path, filename: book_routes.reindex_folder(rel_path) if filename.lower().endswith(".opf")
            else book_routes.index_one(rel_path) if mt.is_uploadable_book(filename) else None)
    host.on("file.deleted", lambda rel_path: book_routes.remove_book(rel_path))
    host.on("file.restored", lambda rel_path: book_routes.index_one(rel_path) if bi.ext_candidate(rel_path) else None)
    host.on("file.renamed",
            lambda old_rel, new_rel: book_routes.rename_book(old_rel, new_rel)
            if mt.is_book_candidate(old_rel) else None)

    # Background indexer, once the server is up.
    host.on_startup(book_routes.start_background)

    host.logger.info("books module: tab + reader + routes + events registered")