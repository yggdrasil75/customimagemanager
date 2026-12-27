"""! @file
@brief What a library scan does with books: their own metadata and cover, the same as an
upload gets, and the shelf rows older scans filled from the file name alone."""
import io
import os
import zipfile

import pytest
from PIL import Image

from cimtest import media_path
from modules.books import book_cover, book_index as bi, book_routes as br

OPF = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
       '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Real Title</dc:title>'
       '<dc:creator>Ann Author</dc:creator><dc:publisher>Pine</dc:publisher>'
       '<meta name="cover" content="c"/></metadata><manifest>'
       '<item id="c" href="images/cover.png" media-type="image/png"/>'
       '<item id="t" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
       '<spine><itemref idref="t"/></spine></package>')


def _epub(path):
    """! @brief A book with its own red cover."""
    red = io.BytesIO()
    Image.new("RGB", (300, 450), (220, 0, 0)).save(red, "PNG")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="content.opf"/></rootfiles></container>')
        z.writestr("content.opf", OPF)
        z.writestr("images/cover.png", red.getvalue())
        z.writestr("c1.xhtml", "<html><body>" + "<p>Some words of a book.</p>" * 200 + "</body></html>")


def _is_red(jpeg):
    """! @brief True for the book's own cover."""
    r, g, b = Image.open(io.BytesIO(jpeg)).convert("RGB").resize((1, 1)).getpixel((0, 0))
    return r > 180 and g < 60 and b < 60


def _row(rel):
    return br._db().execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone()


def _shelf_cover(rel):
    with open(os.path.join(br._cache_dir(), _row(rel)["cover"]), "rb") as f:
        return f.read()


@pytest.fixture
def book(client):
    """! @brief A book copied into the library outside the app."""
    rel = "scan_books/Smith, A - some file.epub"
    os.makedirs(media_path("scan_books"), exist_ok=True)
    _epub(media_path(rel))
    yield rel
    for p in (media_path(rel), os.path.splitext(media_path(rel))[0] + ".xmp"):
        if os.path.exists(p):
            os.remove(p)
    br.remove_book(rel)


def test_a_scan_gives_paths_the_metadata_reader_takes(app, book):
    found = {rel: ap for rel, ap, _v in bi.walk_candidates(app.MEDIA_DIR)}
    assert os.path.isabs(found[book]) and os.path.samefile(found[book], media_path(book))


def test_a_scanned_book_has_its_own_metadata_and_cover(book):
    br._index_background()
    r = _row(book)
    assert (r["title"], r["authors"], r["publisher"]) == ("Real Title", '["Ann Author"]', "Pine")
    assert _is_red(_shelf_cover(book))
    assert _is_red(bi.read_metadata(media_path(book), "epub")["cover_bytes"]), "the file keeps its cover"


def test_a_working_directory_path_names_the_same_book(host, app, book):
    bm = host.get_service("book_metadata")
    assert bm.read(os.path.join(app.MEDIA_DIR, book))["title"] == "Real Title"
    assert bm.read(book)["title"] == "Real Title"


@pytest.mark.parametrize("changed", [False, True])
def test_a_book_an_older_scan_took_for_its_file_name_is_put_right(host, book, changed):
    bm = host.get_service("book_metadata")
    br._index_background()
    drawn = book_cover.generate("some file", ["Smith, A"])
    assert bm.write_cover(media_path(book), "epub", drawn)["written"]
    assert not _is_red(bi.read_metadata(media_path(book), "epub")["cover_bytes"])
    st = os.stat(media_path(book))
    br._db().execute("UPDATE books SET title='some file', authors='[\"Smith, A\"]', publisher='', meta_rev=1, "
                     "mtime=?, size=? WHERE rel_path=?", (st.st_mtime - (60 if changed else 0), st.st_size, book))
    br._note_cover_style(book)
    br._store_cover(book, media_path(book), drawn, file_changed=not changed)
    br._index_background()
    r = _row(book)
    assert (r["title"], r["authors"], r["publisher"]) == ("Real Title", '["Ann Author"]', "Pine")
    assert r["meta_rev"] == bi.META_REV
    assert _is_red(_shelf_cover(book))
    assert _is_red(bi.read_metadata(media_path(book), "epub")["cover_bytes"])
    assert abs(r["mtime"] - os.stat(media_path(book)).st_mtime) < 1e-6


def test_a_title_picked_by_the_user_is_not_taken_for_a_guess(book):
    br._index_background()
    assert br.update_meta(book, {"title": "Mine"})
    br._db().execute("UPDATE books SET meta_rev=1 WHERE rel_path=?", (book,))
    br._db().commit()
    br._index_background()
    assert _row(book)["title"] == "Mine"
