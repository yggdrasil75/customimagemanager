"""! @file
@brief Deleting a book: into the trash bin and back, straight off the disk without the
bin, off the shelf alone, and never a text of the same name beside it."""
import os

import pytest

from cimtest import media_path, post_json
from modules.books import book_routes as br
from modules.books.tests.test_covers import _epub


def _on_shelf(rel):
    """! @brief True while the book has a row."""
    return br._db().execute("SELECT 1 FROM books WHERE rel_path=?", (rel,)).fetchone() is not None


@pytest.fixture
def book(client):
    """! @brief A book on the shelf with a sidecar and a text of the same name beside it."""
    rel, text = "del_book/novel.epub", "del_book/novel.txt"
    os.makedirs(media_path("del_book"), exist_ok=True)
    _epub(media_path(rel), title="Delete Me")
    with open(media_path(text), "w") as f:
        f.write("Another text. " * 300)
    assert br.index_one(rel)["status"] == "book"
    yield rel, text
    for r in (rel, text, "del_book/novel.xmp"):
        if os.path.exists(media_path(r)):
            os.remove(media_path(r))
        br.remove_book(r)


def test_a_deleted_book_is_in_the_trash_and_comes_back(client, host, book):
    if host.get_service("trash") is None:
        pytest.skip("the trash module is off")
    rel, text = book
    assert post_json(client, "/api/books/delete", {"rel_path": rel})["success"]
    assert not os.path.exists(media_path(rel)) and not _on_shelf(rel)
    assert os.path.exists(media_path(text)), "a text beside a book is no sidecar of it"
    item = next(i for i in client.get("/api/trash/list").get_json()["items"] if i["rel_path"] == rel)
    assert item["restorable"]
    assert post_json(client, "/api/trash/restore", {"ids": [item["id"]]})["success"]
    assert os.path.exists(media_path(rel)) and _on_shelf(rel)


def test_without_a_trash_bin_the_file_is_removed(client, host, book, monkeypatch):
    monkeypatch.setitem(host.event_hooks, "file.trash", [])
    rel, _text = book
    assert post_json(client, "/api/books/delete", {"rel_path": rel})["success"]
    assert not os.path.exists(media_path(rel)) and not _on_shelf(rel)


def test_keep_file_only_leaves_the_shelf(client, book):
    rel, _text = book
    assert post_json(client, "/api/books/delete", {"rel_path": rel, "keep_file": True})["success"]
    assert os.path.exists(media_path(rel)) and not _on_shelf(rel)


def test_a_book_that_can_not_be_deleted_stays_on_the_shelf(client, book, monkeypatch):
    rel, _text = book

    def refuse(_rel):
        raise PermissionError("in use")
    monkeypatch.setitem(br.CTX, "delete_file", refuse)
    assert not post_json(client, "/api/books/delete", {"rel_path": rel})["success"]
    assert os.path.exists(media_path(rel)) and _on_shelf(rel)
