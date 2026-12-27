"""! @file
@brief Nothing on the shelf is lost by a re-index: values an older version kept only in the
books row reach the file, a file another program changed wins, and the comic editor's edits
and picked covers stay."""
import io
import os
import time
import zipfile

import pytest
from PIL import Image

from cimtest import media_path, post_json
from modules.books import book_index as bi, book_routes as br
from modules.books.tests.test_covers import _epub


def _row(rel):
    """! @brief The book's shelf row."""
    return br._db().execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone()


def _set_row(rel, **cols):
    """! @brief Change the row alone, as a version whose write did not reach the file left it."""
    cols.setdefault("meta_rev", 0)
    br._db().execute(f"UPDATE books SET {', '.join(k + '=?' for k in cols)} WHERE rel_path=?",
                     (*cols.values(), rel))
    br._db().commit()


def _upsert(rel, force=True):
    """! @brief Index one book as a scan does."""
    ap = media_path(rel)
    return br._upsert_book(rel, ap, bi.classify(ap), force=force)


def _cbz(path, xml):
    """! @brief A three-page comic with this ComicInfo.xml."""
    b = io.BytesIO()
    Image.new("RGB", (20, 30)).save(b, "PNG")
    with zipfile.ZipFile(path, "w") as z:
        for i in range(3):
            z.writestr(f"{i}.png", b.getvalue())
        z.writestr("ComicInfo.xml", xml)


def _picture(color):
    """! @brief A JPEG of one color."""
    b = io.BytesIO()
    Image.new("RGB", (60, 90), color).save(b, "JPEG")
    return b.getvalue()


@pytest.fixture
def shelf(client):
    """! @brief add(rel, make): a book made by make(path) and indexed; removed afterwards."""
    made = []

    def add(rel, make):
        made.append(rel)
        make(media_path(rel))
        assert br.index_one(rel)["status"] == "book"
        return rel
    yield add
    for rel in made:
        for p in (media_path(rel), os.path.splitext(media_path(rel))[0] + ".xmp"):
            if os.path.exists(p):
                os.remove(p)
        br.remove_book(rel)


@pytest.mark.parametrize("force", [True, False])
def test_values_only_the_shelf_had_reach_the_file(shelf, force):
    rel = shelf("keep_row.epub", _epub)
    _set_row(rel, publisher="Pine", isbn="9780306406157", rating=4, series="S", series_index=0,
             identifiers='{"asin": "B1"}')
    _upsert(rel, force=force)
    r = _row(rel)
    assert (r["publisher"], r["isbn"], r["rating"], r["series_index"]) == ("Pine", "9780306406157", 4, 0)
    assert r["meta_rev"] == bi.META_REV
    br.remove_book(rel)
    _upsert(rel)
    r = _row(rel)
    assert (r["publisher"], r["isbn"], r["rating"], r["series"], r["series_index"]) == \
        ("Pine", "9780306406157", 4, "S", 0)
    assert "B1" in r["identifiers"]


def test_a_file_without_a_home_keeps_them_in_the_sidecar(shelf):
    def text(p):
        with open(p, "w") as f:
            f.write("Title: A Plain Tale\nAuthor: Some One\n\n" + "It was a dark night. " * 400)
    rel = shelf("keep_row.txt", text)
    assert br.update_meta(rel, {"rating": 5, "publisher": "Pine", "identifiers": {"pg": "12"}})
    br.remove_book(rel)
    _upsert(rel)
    r = _row(rel)
    assert (r["rating"], r["publisher"]) == (5, "Pine") and "12" in r["identifiers"]


def test_a_file_changed_by_another_program_wins(shelf):
    rel = shelf("changed.cbz", lambda p: _cbz(
        p, "<ComicInfo><Title>One</Title><Series>Old</Series><Number>1</Number>"
           "<Publisher>P</Publisher></ComicInfo>"))
    time.sleep(0.02)
    _cbz(media_path(rel), "<ComicInfo><Title>One</Title><Series>New</Series><Number>9</Number></ComicInfo>")
    assert _upsert(rel, force=False)
    r = _row(rel)
    assert (r["series"], r["series_index"], r["publisher"]) == ("New", 9, "")


def test_the_comic_editors_series_survives_a_book_edit(client, shelf):
    rel = shelf("series.cbz", lambda p: _cbz(
        p, "<ComicInfo><Title>One</Title><Series>Old</Series><Number>1</Number></ComicInfo>"))
    assert post_json(client, "/api/comics/write",
                     {"target": rel, "patch": {"Series": "New", "Number": "7", "Publisher": "P"}})["success"]
    r = _row(rel)
    assert (r["series"], r["series_index"], r["publisher"], r["title"]) == ("New", 7, "P", "One")
    assert br.update_meta(rel, {"title": "Two"})
    _upsert(rel)
    m = bi.read_metadata(media_path(rel), "cbz")
    assert (m["title"], m["series"], m["series_index"], m["publisher"]) == ("Two", "New", 7, "P")


@pytest.mark.parametrize("rel", ["picked.epub", "picked.txt"])
def test_a_picked_cover_stays_through_a_reindex(shelf, rel):
    def make(p):
        if p.endswith(".epub"):
            return _epub(p)
        with open(p, "w") as f:
            f.write("Title: A Tale\nAuthor: Some One\n\n" + "It was a dark night. " * 400)
    shelf(rel, make)
    assert br.cover_state(rel) == "none"
    assert not br.set_cover(rel, b"<html>not a picture</html>")["success"]
    res = br.set_cover(rel, _picture((200, 10, 10)))
    assert res == {"success": True, "file_written": rel.endswith(".epub")}
    assert br.cover_state(rel) == "own"
    _upsert(rel)
    im = Image.open(os.path.join(br._cache_dir(), _row(rel)["cover"])).convert("RGB")
    assert im.getpixel((5, 5))[0] > 150 and im.getpixel((5, 5))[1] < 60


def test_a_comics_cover_is_fixed(shelf):
    rel = shelf("fixed.cbz", lambda p: _cbz(p, "<ComicInfo><Title>One</Title></ComicInfo>"))
    assert br.cover_state(rel) == "fixed" and not br.set_cover(rel, _picture((1, 2, 3)))["success"]


def test_a_book_edit_of_one_field_keeps_the_comic_editors(client, shelf):
    rel = shelf("one_field.cbz", lambda p: _cbz(
        p, "<ComicInfo><Title>One</Title><Series>Old</Series><Number>1</Number></ComicInfo>"))
    assert post_json(client, "/api/comics/write", {"target": rel, "patch": {"Series": "New", "Number": "7"}})["success"]
    assert post_json(client, "/api/books/meta", {"rel_path": rel, "publisher": "Q"})["success"]
    m = bi.read_metadata(media_path(rel), "cbz")
    assert (m["title"], m["series"], m["series_index"], m["publisher"]) == ("One", "New", 7, "Q")
