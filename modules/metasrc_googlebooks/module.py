"""! @file
@brief Google Books - book metadata source (key optional)."""
from urllib.parse import quote

from common import clean_api_key

MANIFEST = {
    "id": "metasrc_googlebooks", "name": "Google Books (books)", "version": "1.0.2",
    "description": "Book metadata from the Google Books API. An API key is optional "
                   "(raises the quota).",
    "core": False, "requires": ["metasrc"], "pip": [], "pip_optional": ["cryptography"], "assets": [],
}


def register(host):
    reg = host.get_service("metasrc")
    host.add_config_key("metasrc_googlebooks_key", default="", validate=clean_api_key, secret=True)
    host.add_settings_field(key="metasrc_googlebooks_key", label="Google Books API key (optional)",
                            kind="text", pane="module")

    def _cover(links):
        """! @brief The address of the largest picture of a volume, "" without one."""
        url = next((links[k] for k in ("large", "medium", "small", "thumbnail", "smallThumbnail")
                    if (links or {}).get(k)), "")
        return url.replace("http://", "https://", 1).replace("&edge=curl", "")

    def detail(vid):
        """! @brief The larger cover a volume's own record has (a search lists thumbnails only)."""
        params = {"fields": "volumeInfo/imageLinks"}
        if host.config.get("metasrc_googlebooks_key"):
            params["key"] = host.config["metasrc_googlebooks_key"]
        v = reg.http_json(f"https://www.googleapis.com/books/v1/volumes/{quote(str(vid), safe='')}", params)
        return {"cover": _cover(v.get("volumeInfo", {}).get("imageLinks"))}

    def search(q):
        params = {"q": f"isbn:{q['isbn']}" if q.get("isbn") else q["q"], "maxResults": 8}
        if host.config.get("metasrc_googlebooks_key"):
            params["key"] = host.config["metasrc_googlebooks_key"]
        out = []
        for it in reg.http_json("https://www.googleapis.com/books/v1/volumes", params).get("items", []):
            v = it.get("volumeInfo", {})
            ids = {x["type"]: x["identifier"] for x in v.get("industryIdentifiers", [])}
            out.append({"id": it["id"], "title": v.get("title", ""),
                        "subtitle": ", ".join(v.get("authors") or []) +
                                    (f" | {v['publishedDate'][:4]}" if v.get("publishedDate") else ""),
                        "thumb": _cover({"thumbnail": (v.get("imageLinks") or {}).get("thumbnail")}) or None,
                        "fields": {"title": v.get("title", ""), "authors": v.get("authors") or [],
                                   "publisher": v.get("publisher", ""), "published": v.get("publishedDate", ""),
                                   "language": v.get("language", ""),
                                   "isbn": ids.get("ISBN_13") or ids.get("ISBN_10", ""),
                                   "description": v.get("description", ""),
                                   "subjects": v.get("categories") or [],
                                   "cover": _cover(v.get("imageLinks")),
                                   "identifiers": {"google": it["id"]}}})
        return out

    reg.register({"id": "googlebooks", "label": "Google Books", "kind": "book", "priority": 5,
                  "search": search, "detail": detail})
