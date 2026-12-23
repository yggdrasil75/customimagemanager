"""! @file
@brief ISBNdb - book metadata source (API key required)."""
import re
import urllib.error
from urllib.parse import quote

from common import clean_api_key

MANIFEST = {
    "id": "metasrc_isbndb", "name": "ISBNdb (books)", "version": "1.0.2",
    "description": "Book metadata from isbndb.com. Needs an ISBNdb API key.",
    "core": False, "requires": ["metasrc"], "pip": [], "pip_optional": ["cryptography"], "assets": [],
    "default_enabled": False,
}


def register(host):
    reg = host.get_service("metasrc")
    host.add_config_key("metasrc_isbndb_key", default="", validate=clean_api_key, secret=True)
    host.add_settings_field(key="metasrc_isbndb_key", label="ISBNdb API key", kind="text", pane="module")

    def _hdr():
        return {"Authorization": host.config.get("metasrc_isbndb_key", "")}

    def _get(what, text, params=None):
        """! @brief One API answer; {} when ISBNdb knows nothing (it says so with a 404).
        @param what  "book" (text is an ISBN) or "books" (text is a search)."""
        try:
            return reg.http_json(f"https://api2.isbndb.com/{what}/{quote(str(text), safe='')}",
                                 params, headers=_hdr()) or {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {}
            raise

    def _cand(b):
        """! @brief A book of the API's as a lookup candidate."""
        authors = [a for a in b.get("authors") or [] if a]
        date = str(b.get("date_published") or "")[:10]
        isbn = b.get("isbn13") or b.get("isbn") or b.get("isbn10") or ""
        return {"id": isbn, "title": b.get("title") or "",
                "subtitle": " | ".join(x for x in (", ".join(authors), date[:4]) if x),
                "thumb": b.get("image"),
                "fields": {"title": b.get("title") or "", "authors": authors,
                           "publisher": b.get("publisher") or "", "published": date,
                           "language": b.get("language") or "", "isbn": isbn,
                           "description": re.sub(r"<[^>]+>", " ", b.get("synopsis") or "").strip(),
                           "subjects": [s for s in b.get("subjects") or [] if s],
                           "cover": b.get("image") or ""}}

    def search(q):
        """! @brief The book of an ISBN, else the books a text search finds."""
        if q.get("isbn"):
            found = _get("book", q["isbn"]).get("book")
            return [_cand(found)] if found else []
        text = str(q.get("q") or "").strip()
        return [_cand(b) for b in _get("books", text, {"pageSize": 8}).get("books") or []] if text else []

    reg.register({"id": "isbndb", "label": "ISBNdb", "kind": "book",
                  "available": lambda: bool(host.config.get("metasrc_isbndb_key")), "search": search})
