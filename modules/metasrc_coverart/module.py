"""! @file
@brief Cover Art Archive - album art by MusicBrainz release (or release group) id.
======================================================================
The `coverart` service:

    svc = host.get_service("coverart")
    svc.front_url(release_id, release_group_id="", size=1200)  -> image URL or ""
    svc.front(release_id, release_group_id="", size=1200)      -> (bytes, ext) or (None, "")
    svc.fetch(url) -> bytes | None, svc.image_ext(bytes) -> ".jpg" | ...   (any image URL,
                                     e.g. an artist picture from Wikimedia Commons)

A release's own front image first, else its release group's. The archive answers 404
for a release without art, which is "no cover", not an error.
"""
import urllib.error
import urllib.request

MANIFEST = {
    "id": "metasrc_coverart", "name": "Cover Art Archive (music)", "version": "1.0.0",
    "description": "Album covers from coverartarchive.org by MusicBrainz release id, for "
                   "the music identify pipeline (no key).",
    "core": False, "requires": ["metasrc"], "pip": [], "assets": [],
}
API = "https://coverartarchive.org"
USER_AGENT = "customimagemanager/1.0 (+https://github.com/yggdrasil75/customimagemanager)"
## @brief The largest image the downloaded art may be (bytes).
MAX_BYTES = 25 * 1024 * 1024
## @brief Thumbnail sizes the archive serves; "" is the original.
SIZES = (250, 500, 1200)


def image_ext(blob):
    """! @brief ".jpg" / ".png" / ".webp" / ".gif" by an image's first bytes, "" otherwise."""
    if blob[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return ".webp"
    if blob[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ""


def pick_front(listing, size=1200):
    """! @brief The front image's URL in a Cover Art Archive listing ({"images": [...]})
    at the nearest served size at or below `size` (the original when larger), or ""."""
    imgs = [i for i in (listing or {}).get("images") or () if isinstance(i, dict)]
    front = next((i for i in imgs if i.get("front")), None) or \
        next((i for i in imgs if "Front" in (i.get("types") or ())), None)
    if not front:
        return ""
    thumbs = front.get("thumbnails") or {}
    fits = [s for s in SIZES if s <= int(size or 0)]
    for s in reversed(fits):
        url = thumbs.get(str(s)) or thumbs.get({250: "small", 500: "large"}.get(s, ""))
        if url:
            return url.replace("http://", "https://")
    return str(front.get("image") or "").replace("http://", "https://")


def fetch_bytes(url, timeout=30):
    """! @brief The body of `url` (None on 404). Raises on other errors."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            blob = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if len(blob) > MAX_BYTES:
        raise RuntimeError("cover image too large")
    return blob


class Service:
    """! @brief The `coverart` service."""

    def __init__(self, reg, fetch=fetch_bytes):
        """! @brief Keep the metasrc registry and the byte fetcher (replaceable in tests)."""
        self.reg, self.fetch = reg, fetch
        self.image_ext = image_ext

    def _listing(self, kind, mbid):
        """! @brief The archive's image listing of a release / release-group, {} when none."""
        try:
            return self.reg.http_json(f"{API}/{kind}/{mbid}") or {}
        except urllib.error.HTTPError as e:
            if e.code in (404, 400):
                return {}
            raise

    def front_url(self, release_id, release_group_id="", size=1200):
        """! @brief The front cover's URL, "" when the archive has none."""
        for kind, mbid in (("release", release_id), ("release-group", release_group_id)):
            if mbid:
                url = pick_front(self._listing(kind, mbid), size)
                if url:
                    return url
        return ""

    def front(self, release_id, release_group_id="", size=1200):
        """! @brief (image bytes, extension) of the front cover, (None, "") when none."""
        url = self.front_url(release_id, release_group_id, size)
        blob = self.fetch(url) if url else None
        ext = image_ext(blob or b"")
        return (blob, ext) if blob and ext else (None, "")


def register(host):
    """! @brief Publish the `coverart` service."""
    host.provide_service("coverart", Service(host.get_service("metasrc")))
