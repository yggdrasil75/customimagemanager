"""! @file
@brief comic_metadata: comic.json page rules (declared order, missing pages dropped,
new ones appended, the cover), the keyword home of a folder comic's cover page, and
the import of an old comic.json's "tags" (read until the cover's first tag write, then
dropped so it cannot come back)."""
import json
import os
import shutil

import pytest
from PIL import Image

FOLDER = "comic_meta_test"


@pytest.fixture
def comic(app, host):
    base = os.path.join(app.MEDIA_DIR, FOLDER)
    os.makedirs(base, exist_ok=True)
    made = []

    def make(pages, data):
        for i, name in enumerate(pages):
            p = os.path.join(base, name)
            Image.new("RGB", (16, 12), (i * 40 % 255, 10, 10)).save(p, "JPEG")
            made.append(f"{FOLDER}/{name}")
        with open(os.path.join(base, "comic.json"), "w", encoding="utf-8") as f:
            json.dump(data, f)
        for rel in made:
            host.core.index_file(rel, force=True)
        return base
    yield make
    for rel in made:
        app._purge_file_everywhere(rel)
    shutil.rmtree(base, ignore_errors=True)


def _svc(host):
    return host.get_service("comic_metadata")


def test_page_order_and_cover(host, comic):
    comic(["a.jpg", "b.jpg", "c.jpg"], {"pages": ["c.jpg", "gone.jpg", "a.jpg"]})
    cj = _svc(host).comic_json
    assert cj.ordered_pages(FOLDER) == ["c.jpg", "a.jpg", "b.jpg"]
    assert cj.cover(FOLDER) == f"{FOLDER}/c.jpg"
    assert cj.cover(FOLDER, {"cover": "b.jpg"}) == f"{FOLDER}/b.jpg"
    assert cj.comic_folder_of(f"{FOLDER}/c.jpg")[0] == FOLDER
    assert cj.comic_folder_of(f"{FOLDER}/a.jpg") == (None, None)      # not the cover
    assert cj.comic_folder_of("elsewhere/x.jpg") == (None, None)


def test_legacy_tags_are_a_home_of_the_cover_only(host, comic):
    from modules.comic_metadata import module as cm
    comic(["p1.jpg", "p2.jpg"], {"cover": "p1.jpg", "tags": ["x"]})
    assert cm.has_legacy_tags(f"{FOLDER}/p1.jpg")
    assert not cm.has_legacy_tags(f"{FOLDER}/p2.jpg")
    assert not cm.has_legacy_tags("")
    assert not hasattr(_svc(host), "keywords"), "keywords are the tagging module's"


def test_old_comic_json_tags_import_then_drop(app, host, comic):
    base = comic(["p1.jpg", "p2.jpg"], {"title": "T", "tags": ["cat", "?dog", "character:reimu"]})
    cover = f"{FOLDER}/p1.jpg"
    # the legacy list is the cover's dc:subject until something writes one
    got = host.get_service("metadata").read(cover, ["xmp:dc:subject"])["xmp:dc:subject"]
    assert got == ["cat", "?dog", "character:reimu"]

    tg = host.get_service("tagging")
    if tg is None:
        pytest.skip("tagging module off")
    tags = tg.get(cover)
    assert {"tag": "general:cat", "confirmed": True} in tags
    assert {"tag": "general:dog", "confirmed": False} in tags          # legacy "?" = suggestion
    assert {"tag": "character:reimu", "confirmed": True} in tags
    assert tg.get(f"{FOLDER}/p2.jpg") == []                           # only the cover carries them

    # the first tag write puts everything in the cover's tree and drops the old copy
    assert tg.remove(cover, ["general:cat"])["success"]
    with open(os.path.join(base, "comic.json"), encoding="utf-8") as f:
        data = json.load(f)
    assert "tags" not in data and data["title"] == "T"
    tags = tg.get(cover)
    assert all(t["tag"] != "general:cat" for t in tags)               # removed stays removed
    assert {"tag": "character:reimu", "confirmed": True} in tags
    assert {"tag": "general:dog", "confirmed": False} in tags


def test_comicinfo_service_is_published(host):
    ci = host.get_service("comicinfo")
    assert ci is not None and callable(ci["read"]) and callable(ci["write"])
    assert "groups" in _svc(host).comicinfo.schema() or _svc(host).comicinfo.schema()
