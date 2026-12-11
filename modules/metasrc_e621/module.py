"""! @file
@brief e621 - photo tag source (md5 match, or tag search; no key)."""
MANIFEST = {
    "id": "metasrc_e621", "name": "e621 (photos)", "version": "1.0.0",
    "description": "Tags, artist and source URL for an image found on e621.net by md5; "
                   "the search box doubles as a tag query.",
    "core": False, "requires": ["metasrc"], "pip": [], "assets": [],
    "default_enabled": False,
}
_API = "https://e621.net"
## @brief e621's tag categories and the tagging namespace each goes to (lore / invalid skipped).
_CATEGORIES = (("artist", "artist"), ("character", "character"), ("copyright", "copyright"),
               ("species", "species"), ("general", "general"), ("meta", "meta"))


def _tags(t):
    """! @brief A post's tag groups as namespaced tag texts ("species:red fox"), so the
    tagging module files each under its e621 category."""
    return [f"{ns}:{str(x).replace('_', ' ')}" for k, ns in _CATEGORIES for x in (t.get(k) or []) if x]


def register(host):
    reg = host.get_service("metasrc")

    def _posts(tags, limit):
        return reg.http_json(f"{_API}/posts.json", {"tags": tags, "limit": limit}).get("posts", [])

    def search(q):
        posts = _posts(f"md5:{q['md5']}", 1) if q.get("md5") else []
        stem = (q.get("rel_path") or "").rsplit("/", 1)[-1].rsplit(".", 1)[0]
        if not posts and q.get("q") and q["q"] != stem:
            posts = _posts(q["q"], 8)
        out = []
        for p in posts:
            t = p.get("tags") or {}
            out.append({"id": p.get("id"), "title": f"post #{p.get('id')}",
                        "subtitle": ", ".join(t.get("artist", [])[:3]),
                        "thumb": (p.get("preview") or {}).get("url"),
                        "fields": {"tags": _tags(t),
                                   "artist": ", ".join(t.get("artist", [])).replace("_", " "),
                                   "source_url": (p.get("sources") or [f"{_API}/posts/{p.get('id')}"])[0]}})
        return out

    reg.register({"id": "e621", "label": "e621", "kind": "photo", "search": search})
