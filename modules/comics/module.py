"""! @file
@brief Comics module - folder comics and comic archives.
======================================================================
Two shapes of the same thing:
  * a folder of page images with a comic.json (the `comics` table and
    files.comic_folder are caches): create / edit / delete / read in the
    comic modal, page-wise Smart Tag pipeline, box-all;
  * cbz / cbr / cb7 / cbt archives, which stay books (the books module
    shelves and reads them) but whose extensions, mimes and page rendering /
    panel analysis are owned here (comic_pages.py via the books module's
    'book_archive' service).
"""
from . import comic_id
from . import comics_core as cc
from . import comic_pages as cp

MANIFEST = {
    "id":          "comics",
    "name":        "Comics",
    "version":     "1.1.4",
    "description": "Folder comics (comic.json, reader modal, page pipeline) and comic "
                   "archive (cbz/cbr/cb7) page rendering for the books shelf.",
    "core":        False,
    "requires":    ["books", "comic_metadata"],
    "after":       ["boxes", "pipeline", "tagging", "vlm"],
    "pip":         [],
    "assets":      ["comic.js"],
}

_DDL = """
-- A comic is a folder of ordered page images plus its own metadata.
-- Source of truth is <folder>/comic.json (portable); this is a cache.
CREATE TABLE IF NOT EXISTS comics (
    folder      TEXT PRIMARY KEY,
    title       TEXT,
    author      TEXT,
    description TEXT,
    tags        TEXT,       -- unused: a comic's tags are the tagging module's
    characters  TEXT,
    cover       TEXT,
    page_order  TEXT,
    created     REAL,
    mtime       REAL
);
"""

_ARCHIVE_EXTS = [".cbz", ".cbr", ".cb7", ".cbt", ".cba"]
_MIME = {".cbz": "application/vnd.comicbook+zip", ".cbr": "application/vnd.comicbook-rar",
         ".cb7": "application/x-cb7", ".cbt": "application/x-cbt"}


def _migrate(db):
    try:
        db.execute("ALTER TABLE files ADD COLUMN comic_folder TEXT DEFAULT ''")
        db.commit()
    except Exception:
        pass


def register(host):
    cc._bind(host)
    cp.BOOKS = host.get_service("book_archive")
    host.add_table(_DDL, kind="mirrored", check=_migrate)  # source of truth: <folder>/comic.json
    def _tier_hint(rels):
        """! @brief {rel: {"view_bytes": size / pages}} of the comic archives among `rels`
        (the books module shelves them, with their page count): a comic page is a whole
        picture, so archives go to slower storage than text books. A comic kept as a folder
        of pictures needs nothing: each page is placed by its own size."""
        out = {}
        for i in range(0, len(rels), 500):
            part = rels[i:i + 500]
            for r in host.db().execute(
                    "SELECT rel_path, size, page_count FROM books WHERE kind = 'comic' "
                    "AND page_count > 0 AND size > 0 AND rel_path IN (%s)" % ",".join("?" * len(part)),
                    part):
                out[r["rel_path"]] = {"view_bytes": r["size"] / r["page_count"]}
        return out

    # identify: what an archive's bytes are, for checking its name against its content;
    # tier_hint: bytes per page, for the storage tiers
    host.extend_media_type("book", exts=_ARCHIVE_EXTS, mime_map=_MIME, group="comic",
                           identify=comic_id.identify, tier_hint=_tier_hint)
    for key, label in (("comics.make", "Make / create comic"), ("comics.edit", "Edit comic pages"),
                       ("comics.delete", "Delete comic")):
        host.register_feature(key, label, section="comics", section_label="Comics", default="write",
                              role_defaults={"viewer": "block"})
    host.add_route("/api/comic", cc.api_comic_get, feature="tab.gallery")
    host.add_button("gallery_tools", "make_comic", host.core.t("comics.ui.make_comic", "Make comic"),
                    url="/api/comic_create", web_call="makeComic()", needs="folder", feature="comics.make",
                    on_done="reload",
                    title=host.core.t("comics.ui.make_comic_title", "Package the current folder as a comic"),
                    confirm=host.core.t("comics.ui.make_comic_title", "Package the current folder as a comic") + "?")
    host.add_route("/api/comic_create", cc.api_comic_create, methods=["POST"], feature="comics.make", level="write", action='comic_create', fields=('folder', 'title'))
    host.add_route("/api/comic_update", cc.api_comic_update, methods=["POST"], feature="comics.edit", level="write", action='comic_update', fields=('folder', 'title'))
    host.add_route("/api/comic_delete", cc.api_comic_delete, methods=["POST"], feature="comics.delete", level="write", action='comic_delete', fields=('folder',))
    host.add_route("/api/comic_pipeline", cc.comic_pipeline_route, methods=["POST"], feature="ai.smarttag", level="write")
    host.add_route("/api/comics/schema", cc.api_comics_schema, feature="comics.edit")
    host.add_route("/api/comics/open", cc.api_comics_open, feature="tab.gallery")
    host.add_route("/api/comics/write", cc.api_comics_write, methods=["POST"], feature="comics.edit", level="write", action="comic_meta", fields=("target",))
    host.add_asset("comic.js")
    host.register_centre_pane("comic_pane.html")
    host.register_controls_pane("comic", "comic_editor.html", feature="comics.edit", label="Comic",
                                kinds=("comic",))

    # Pages of a comic folder never appear in the flat gallery / folder counts.
    host.register_gallery_filter("(comic_folder IS NULL OR comic_folder='')")

    host.on("library.reconcile", lambda: cc._scan_comics())

    def _joined(rel_path):
        folder = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
        if folder and cc._load_comic_json(folder) is not None:
            cc._set_comic_membership(folder)
    host.on("upload.stored", lambda rel_path, filename: _joined(rel_path))
    host.on("file.renamed", lambda old_rel, new_rel: _joined(new_rel))

    def _folder_renamed(old_folder, new_folder):
        """! @brief A moved folder takes its comics along: each comic under it is read
        again from its comic.json at the new place (pages and cover are names inside
        the folder, so only the folder key changes)."""
        db = host.db()
        rows = db.execute("SELECT folder FROM comics WHERE folder=? OR folder LIKE ?",
                          (old_folder, old_folder + "/%")).fetchall()
        for r in rows:
            old = r["folder"]
            new = new_folder + old[len(old_folder):]
            data = cc._load_comic_json(new)
            db.execute("DELETE FROM comics WHERE folder=?", (old,))
            db.commit()
            if data is not None:
                cc._upsert_comic_row(new, data)
                cc._set_comic_membership(new)
    host.on("folder.renamed", _folder_renamed)

    host.provide_service("comic_pages", {
        "archive": cc.archive_pages, "page_bgr": cp.page_bgr, "analyze_page": cp.analyze_page,
        "order_panels": cp.order_panels, "assign_panel": cp._assign_panel,
        "build_text": cp.build_text})
    host.provide_service("comics", {"folders": cc._comic_folder_set,
                                    "load": cc._load_comic_json, "pages": cc._comic_ordered_pages})
    host.logger.info("comics module: registered folder comics + archive page rendering")