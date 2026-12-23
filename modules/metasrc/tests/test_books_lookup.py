"""! @file
@brief Book lookups: what counts as an ISBN, ISBNdb's requests and replies, the fall back from
an unknown ISBN to a text search, and a result's cover downloaded into the book."""
import io
import os
import urllib.error

import pytest
from PIL import Image

from cimtest import media_path, post_json
from modules.books import book_index as bi, book_routes as br
from modules.books.tests.test_covers import _epub
from modules.metasrc.module import as_isbn, merge_fields
from modules.metasrc_googlebooks import module as googlebooks
from modules.metasrc_isbndb import module as isbndb
from modules.metasrc_openlibrary import module as openlibrary

ISBN = "9780306406157"


class _Host:
    """! @brief Enough of the module host to register one book source; `answer(url, params)` is the web."""

    def __init__(self, module, answer):
        self.config = {"metasrc_isbndb_key": "k"}
        self.asked = []
        self.answer = answer
        module.register(self)

    def get_service(self, _name):
        return self

    def add_config_key(self, *_a, **_kw):
        pass

    add_settings_field = add_config_key

    def register(self, source):
        self.source = source

    def http_json(self, url, params=None, headers=None):
        self.asked.append(url)
        return self.answer(url, params)


def _missing(url, _params):
    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)


def test_as_isbn():
    assert as_isbn("978-0-306-40615-7") == as_isbn(" ISBN: 978 0 306 40615 7 ") == ISBN
    assert as_isbn("ISBN-10: 0-306-40615-2") == "0306406152" and as_isbn("043942089x") == "043942089X"
    assert as_isbn("1984") == as_isbn("The Salt Road") == as_isbn("1234567890123") == as_isbn(None) == ""


def test_isbndb_quotes_its_search_and_takes_a_404_as_nothing():
    h = _Host(isbndb, lambda url, params: {"books": [
        {"title": "Salt", "authors": None, "date_published": 1999, "isbn13": ISBN, "image": "https://i/c.jpg",
         "synopsis": "<p>Hi</p>", "subjects": [None, "Sea"]}]})
    got = h.source["search"]({"q": "Salt & Sea/Ann B?"})[0]
    assert h.asked == ["https://api2.isbndb.com/books/Salt%20%26%20Sea%2FAnn%20B%3F"]
    f = got["fields"]
    assert (f["authors"], f["published"], f["isbn"], f["cover"]) == ([], "1999", ISBN, "https://i/c.jpg")
    assert f["description"] == "Hi" and f["subjects"] == ["Sea"]
    h = _Host(isbndb, _missing)
    assert h.source["search"]({"q": "x", "isbn": ISBN}) == [] and h.asked == [f"https://api2.isbndb.com/book/{ISBN}"]
    assert h.source["search"]({"q": ""}) == []


def test_openlibrary_keeps_the_isbn_asked_for():
    h = _Host(openlibrary, lambda url, params: {"docs": [
        {"key": "/works/OL1W", "title": "Salt", "isbn": ["9781111111111", ISBN], "cover_i": 5}]})
    f = h.source["search"]({"q": "x", "isbn": ISBN})[0]["fields"]
    assert f["isbn"] == ISBN and f["cover"].endswith("/5-L.jpg")
    assert h.source["search"]({"q": "salt"})[0]["fields"]["isbn"] == "9781111111111"


def test_googlebooks_detail_gives_the_large_cover():
    h = _Host(googlebooks, lambda url, params: {"volumeInfo": {"imageLinks": {
        "thumbnail": "http://b/t?zoom=1&edge=curl", "large": "http://b/l?zoom=4&edge=curl"}}})
    assert h.source["detail"]("a b") == {"cover": "https://b/l?zoom=4"} and h.asked[0].endswith("/a%20b")


def test_identifiers_are_joined():
    cur, new = {"asin": "B1", "google": "old"}, {"google": "new", "openlibrary": "OL1W"}
    assert merge_fields("book", {"identifiers": cur}, {"identifiers": new}, False) == \
        {"identifiers": {"asin": "B1", "google": "old", "openlibrary": "OL1W"}}
    assert merge_fields("book", {"identifiers": cur}, {"identifiers": new}, True)["identifiers"]["google"] == "new"
    assert merge_fields("book", {"identifiers": cur}, {"identifiers": {"asin": "B1"}}, True) == {}


@pytest.fixture
def lookup(client, host):
    """! @brief (rel, queries, downloads): a shelved EPUB and a fake book source that knows no ISBN."""
    reg = host.get_service("metasrc")
    rel, asked, fetched = "lookup_cover.epub", [], []
    b = io.BytesIO()
    Image.new("RGB", (60, 90), (10, 200, 10)).save(b, "JPEG")

    def search(q):
        asked.append((q["isbn"], q["q"]))
        return [] if q["isbn"] else [{"id": 1, "title": "hit", "fields": {
            "publisher": "Pine", "cover": "https://img/c.jpg"}}]
    real = reg.http_image
    reg.register({"id": "_fakebook", "label": "Fake", "kind": "book", "search": search})
    reg.http_image = lambda url: fetched.append(url) or b.getvalue()
    _epub(media_path(rel))
    br.index_one(rel)
    yield rel, asked, fetched
    reg._sources.pop("_fakebook", None)
    reg.http_image = real
    os.remove(media_path(rel))
    br.remove_book(rel)


def _search(client, rel, q=""):
    return post_json(client, "/api/metasrc/search", {"kind": "book", "rel_path": rel, "source": "_fakebook", "q": q})


def _apply(client, rel, fields, overwrite=False):
    return post_json(client, "/api/metasrc/apply", {"kind": "book", "rel_path": rel, "source": "_fakebook",
                                                    "id": 1, "fields": fields, "overwrite": overwrite})


def test_an_unknown_isbn_falls_back_and_a_typed_search_is_used(client, lookup):
    rel, asked, _ = lookup
    br.update_meta(rel, {"isbn": ISBN})
    assert _search(client, rel)["candidates"]
    assert [a[0] for a in asked] == [ISBN, ""]
    asked.clear()
    _search(client, rel, "another book")
    assert asked == [("", "another book")]
    asked.clear()
    assert not _search(client, rel, "0-306-40615-2")["candidates"]
    assert asked == [("0306406152", "0-306-40615-2")]


def test_the_cover_is_downloaded_into_the_book(client, lookup):
    rel, _, fetched = lookup
    refused = _apply(client, rel, {"cover": "http://localhost/secret"})
    assert refused["success"] and not refused["written"] and not fetched
    fields = _search(client, rel)["candidates"][0]["fields"]
    j = _apply(client, rel, fields)
    assert set(j["written"]) == {"publisher", "cover"} and fetched == ["https://img/c.jpg"], j
    assert br.cover_state(rel) == "own"
    m = bi.read_metadata(media_path(rel), "epub")
    assert m["publisher"] == "Pine"
    assert Image.open(io.BytesIO(m["cover_bytes"])).convert("RGB").getpixel((5, 5))[1] > 150
    assert "cover" not in _apply(client, rel, fields)["written"]
    assert "cover" in _apply(client, rel, fields, overwrite=True)["written"]
