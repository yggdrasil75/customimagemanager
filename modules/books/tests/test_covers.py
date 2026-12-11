"""! @file
@brief Generated covers: a book whose file has no cover gets one from its title /
author, written into the format's own cover slot (EPUB manifest + meta, FB2
coverpage + binary, DOCX package thumbnail) and read back from there; formats with
no slot keep it in the app only; the setting turns it off. (The format-level cover
writes are tested in modules/book_metadata/tests.)"""
import io
import os
import zipfile

from PIL import Image

from cimtest import media_path
from modules.books import book_cover, book_index as bi, book_routes as br


def _epub(path, title="No Cover Here", version="2.0"):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:'
                   'opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"'
                   ' media-type="application/oebps-package+xml"/></rootfiles></container>')
        para = "<p>" + "The quick brown fox jumps over the lazy dog. " * 30 + "</p>"
        z.writestr("OEBPS/c1.xhtml", f"<html><body><h1>One</h1>{para}</body></html>")
        z.writestr("OEBPS/content.opf",
                   f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="{version}">'
                   '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   f'<dc:title>{title}</dc:title><dc:creator>Ann Author</dc:creator><dc:language>en</dc:language>'
                   '</metadata><manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
                   '</manifest><spine><itemref idref="c1"/></spine></package>')
    return str(path)


def test_generated_cover_is_a_portrait_jpeg():
    data = book_cover.generate("A Title " * 20, ["One", "Two", "Three"], "A Series", 2.5)
    im = Image.open(io.BytesIO(data))
    assert im.format == "JPEG" and im.size == book_cover.SIZE
    # the same book always gets the same colour
    a = Image.open(io.BytesIO(book_cover.generate("Same", ["X"]))).getpixel((5, 5))
    b = Image.open(io.BytesIO(book_cover.generate("Same", ["X"]))).getpixel((5, 5))
    assert a == b


def _row(rel):
    return br._db().execute("SELECT cover, mtime FROM books WHERE rel_path=?", (rel,)).fetchone()


def test_indexing_a_coverless_epub_gives_it_one(client):
    rel = "cover_gen_book.epub"
    p = _epub(media_path(rel), title="Shelf Without Cover")
    try:
        br.index_one(rel)
        r = _row(rel)
        assert r and r["cover"], "no cover on the shelf"
        assert abs(r["mtime"] - os.stat(p).st_mtime) < 1e-6        # no re-index for our own write
        assert bi.read_metadata(p, "epub").get("cover_bytes")       # it is in the file
        assert client.get("/api/books/cover/" + rel).status_code == 200
    finally:
        os.remove(p)
        br.remove_book(rel)


def test_text_book_gets_a_cached_cover_and_the_setting_turns_it_off(client, monkeypatch):
    rel = "cover_gen_tale.txt"
    p = media_path(rel)
    with open(p, "w") as f:
        f.write("Title: A Plain Tale\nAuthor: Some One\n\n" + "It was a dark night. " * 400)
    try:
        br.index_one(rel)
        assert _row(rel)["cover"]                                   # cache only: no slot in a .txt
        assert open(p).read().startswith("Title: A Plain Tale")
        br.remove_book(rel)
        monkeypatch.setitem(br.CTX, "generate_covers", lambda: False)
        br.index_one(rel)
        assert not _row(rel)["cover"]
        assert br.backfill_covers() == 0
        monkeypatch.setitem(br.CTX, "generate_covers", lambda: True)
        assert br.backfill_covers() >= 1 and _row(rel)["cover"]      # books shelved while it was off
    finally:
        os.remove(p)
        br.remove_book(rel)

def test_backfill_reaches_books_after_ones_that_cannot_get_a_cover(client, monkeypatch):
    """A run of books that can't get a cover never stops the backfill of the ones after
    them (it pages by name, not by how many got one), and turning the setting on runs it."""
    rels = ["cover_fill_%02d.txt" % i for i in range(5)]
    for rel in rels:
        with open(media_path(rel), "w") as f:
            f.write("Title: Book %s\nAuthor: A. Writer\n\n" % rel + "Words go here. " * 800)
    try:
        monkeypatch.setitem(br.CTX, "generate_covers", lambda: False)
        for rel in rels:
            br.index_one(rel)
            assert not _row(rel)["cover"]
        monkeypatch.setitem(br.CTX, "generate_covers", lambda: True)
        real = br.make_cover
        # the first three can't get one: a page of 2 would see no progress at all
        monkeypatch.setattr(br, "make_cover", lambda rp, ap, fmt, meta=None:
                            (False, None) if rp in rels[:3] else real(rp, ap, fmt, meta))
        orig_page = br._backfill_page
        monkeypatch.setattr(br, "_backfill_page", lambda after, limit: orig_page(after, 2))
        assert br.backfill_all() == 2
        assert [bool(_row(r)["cover"]) for r in rels] == [False, False, False, True, True]
    finally:
        for rel in rels:
            os.remove(media_path(rel))
            br.remove_book(rel)


def test_turning_book_covers_on_backfills(client, host):
    rel = "cover_turn_on.txt"
    with open(media_path(rel), "w") as f:
        f.write("Title: Late Cover\nAuthor: B. Writer\n\n" + "More words here. " * 800)
    saved = host.config.get("books_generate_covers", True)
    try:
        client.post("/api/update_settings", json={"books_generate_covers": False})
        br.index_one(rel)
        assert not _row(rel)["cover"]
        r = client.post("/api/update_settings", json={"books_generate_covers": True}).get_json()
        assert r["success"] and not r.get("errors"), r
        import time
        for _ in range(100):
            if _row(rel)["cover"]:
                break
            time.sleep(0.1)
        assert _row(rel)["cover"]
    finally:
        host.set_config("books_generate_covers", saved, save=False)
        os.remove(media_path(rel))
        br.remove_book(rel)


def test_passage_embedding_is_a_background_sweep(app, host):
    """Text embedding gets the Models tab's "Run in background" switch and progress bar:
    the books module embeds shelved books' passages as a background sweep."""
    caps = {c["id"]: c for c in app._models_payload()}
    assert caps.get("embed.text", {}).get("background") is True or "embed.text" not in caps
    sw = host.background_sweeps["embed.text"]
    assert sw["takes_after"] and sw["progress"] is not None
    db = host.db()
    prog = br.sweep_progress(db)
    assert set(prog) == {"done", "total"} and prog["done"] <= prog["total"]
    todo = br.sweep_pending(db, 5)
    assert isinstance(todo, list)
