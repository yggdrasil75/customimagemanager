"""! @file
@brief Cover Art Archive: the front image picked from a listing at the asked size, the
release group as the fallback, image sniffing, and "no art" (404) as no cover."""
import urllib.error

from modules.metasrc_coverart import module as mod

LISTING = {"images": [
    {"front": False, "types": ["Back"], "image": "http://x/back.jpg", "thumbnails": {}},
    {"front": True, "types": ["Front"], "image": "http://coverartarchive.org/release/r/1.jpg",
     "thumbnails": {"250": "http://x/250.jpg", "500": "http://x/500.jpg", "1200": "http://x/1200.jpg",
                    "small": "http://x/250.jpg", "large": "http://x/500.jpg"}}]}
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16


def test_pick_front():
    assert mod.pick_front(LISTING, 1200) == "https://x/1200.jpg"
    assert mod.pick_front(LISTING, 600) == "https://x/500.jpg"
    assert mod.pick_front(LISTING, 100) == "https://coverartarchive.org/release/r/1.jpg"
    assert mod.pick_front({"images": [LISTING["images"][0]]}) == ""
    assert mod.pick_front(None) == ""


def test_image_ext():
    assert mod.image_ext(JPEG) == ".jpg"
    assert mod.image_ext(b"\x89PNG\r\n\x1a\n....") == ".png"
    assert mod.image_ext(b"RIFF\0\0\0\0WEBPVP8 ") == ".webp"
    assert mod.image_ext(b"<html>") == ""


class _Reg:
    def __init__(self, listings):
        self.listings, self.urls = listings, []

    def http_json(self, url, *a, **k):
        self.urls.append(url)
        if url not in self.listings:
            raise urllib.error.HTTPError(url, 404, "not found", None, None)
        return self.listings[url]


def test_front_falls_back_to_the_release_group():
    reg = _Reg({f"{mod.API}/release-group/rg": LISTING})
    fetched = []
    svc = mod.Service(reg, fetch=lambda u: fetched.append(u) or JPEG)
    assert svc.front("rel", "rg") == (JPEG, ".jpg")
    assert reg.urls == [f"{mod.API}/release/rel", f"{mod.API}/release-group/rg"]
    assert fetched == ["https://x/1200.jpg"]


def test_no_art_is_no_cover():
    svc = mod.Service(_Reg({}), fetch=lambda u: JPEG)
    assert svc.front("rel") == (None, "")
    svc = mod.Service(_Reg({f"{mod.API}/release/rel": LISTING}), fetch=lambda u: b"<html>")
    assert svc.front("rel") == (None, "")
