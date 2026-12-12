"""! @file
@brief Book genre regrouping: the genre code is the music module's copy, the book tree is
consistent, subjects in their many shapes find their place (plain, BISAC paths, library
headings), the plan tags paths and replaces the flat genre tags they cover, and a book on
the shelf gets genre:Fantasy|... tags through the regroup route."""
import io
import json
import os
import time
import zipfile

import pytest

from modules.books import book_genres as bg
from modules.books import genres as gnr


@pytest.fixture(scope="module")
def gm():
    tree, aliases = gnr.load_tree()
    return gnr.GenreMap(tree, aliases)


def test_genre_code_is_the_music_copy():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "genres.py"), encoding="utf-8") as a, \
            open(os.path.join(here, "..", "music", "genres.py"), encoding="utf-8") as b:
        assert a.read() == b.read(), "modules/books/genres.py and modules/music/genres.py must stay identical"


def test_book_tree_is_consistent():
    with open(gnr.TREE_FILE, encoding="utf-8") as fh:
        data = json.load(fh)
    assert gnr.TREE_FILE.replace(os.sep, "/").endswith("books/genre_tree.json")
    seen = {}

    def walk(node, path):
        items = node.items() if isinstance(node, dict) else [(n, []) for n in node]
        for name, kids in items:
            k = gnr.key(name)
            assert k not in seen, f"{name} is in the tree twice: {seen.get(k)} and {path}"
            seen[k] = path + [name]
            walk(kids, path + [name])
    walk(data["tree"], [])
    for alias, target in data["aliases"].items():
        assert gnr.key(target) in seen, f"alias {alias} -> {target}: not in the tree"
        assert gnr.key(alias) not in seen, f"alias {alias} shadows a tree name"


@pytest.mark.parametrize("subject,path", [
    ("high fantasy", ["Fantasy", "High Fantasy"]),
    ("Low Fantasy", ["Fantasy", "Low Fantasy"]),
    ("dark fantasy", ["Fantasy", "Dark Fantasy"]),
    ("Medieval fantasy", ["Fantasy", "Medieval Fantasy"]),
    ("FICTION / Fantasy / Epic", ["Fantasy", "High Fantasy", "Epic Fantasy"]),
    ("Fiction / Fantasy / General", ["Fantasy"]),
    ("Fantasy fiction -- Juvenile", ["Fantasy"]),
    ("Sci-Fi", ["Science Fiction"]),
    ("Grimdark", ["Fantasy", "Dark Fantasy", "Grimdark"]),
    ("Dragons -- Fiction", ["Fiction"]),
    ("Knitting patterns", None),
])
def test_subjects_find_their_place(gm, subject, path):
    assert bg.place(gm, subject) == path


def test_plan(gm):
    p = bg.regroup_plan(gm, ["Fiction", "FICTION / Fantasy / Epic", "Dragons -- Fiction", "Knitting"],
                        ["genre:dark fantasy", "genre:Polka"])
    # Fiction is dropped next to a precise genre; an unplaced subject or tag is left alone
    assert p == {"add": ["genre:Fantasy|High Fantasy|Epic Fantasy", "genre:Fantasy|Dark Fantasy"],
                 "remove": ["genre:dark fantasy"]}
    assert bg.regroup_plan(gm, ["Fiction"], []) == {"add": ["genre:Fiction"], "remove": []}
    assert bg.regroup_plan(gm, [], []) == {"add": [], "remove": []}
    rules = gnr.GenreMap(*gnr.load_tree(), [{"name": "Knitting", "path": "Crafts|Knitting"}])
    assert bg.regroup_plan(rules, ["Knitting"], [])["add"] == ["genre:Crafts|Knitting"]


def _book(client, rel, tries=40):
    for _ in range(tries):
        for b in client.get("/api/books/list").get_json().get("books", []):
            if b["rel_path"] == rel:
                return b
        time.sleep(0.25)
    return None


def _epub(subjects):
    """! @brief A minimal epub whose OPF lists `subjects` as dc:subject."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml",
                   '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:'
                   'opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"'
                   ' media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/p.xhtml", "<html><body><p>" + "Once upon a time. " * 40 + "</p></body></html>")
        subj = "".join(f"<dc:subject>{s_}</dc:subject>" for s_ in subjects)
        z.writestr("OEBPS/content.opf",
                   '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0">'
                   '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Genre Test</dc:title>'
                   '<dc:creator>Ann Author</dc:creator>' + subj + '</metadata><manifest>'
                   '<item id="p" href="p.xhtml" media-type="application/xhtml+xml"/></manifest>'
                   '<spine><itemref idref="p"/></spine></package>')
    return b.getvalue()


def test_regroup_route_tags_a_shelved_book(app, client, host, upload):
    tg = host.get_service("tagging")
    if tg is None or bg.CTX.get("host") is None:
        pytest.skip("books or tagging off")
    subjects = ["FICTION / Fantasy / Epic", "Dragons -- Fiction"]
    j = upload._post({"file": (io.BytesIO(_epub(subjects)), "genres.epub"), "mode": "sync", "folder": ""},
                     "genres.epub")
    assert j.get("media_kind") == "book", j
    rel = j["filename"]
    try:
        b = _book(client, rel)
        assert b and b.get("subjects") == subjects, b
        tg.add(rel, ["medieval fantasy"], ns="genre")
        j = client.post("/api/books/genres/regroup", json={"rel_paths": [rel]}).get_json()
        assert j["success"], j
        tags = {t["tag"].lower() for t in tg.get(rel)}
        assert "genre:fantasy|high fantasy|epic fantasy" in tags
        assert "genre:fantasy|medieval fantasy" in tags and "genre:medieval fantasy" not in tags
        assert not any(t.startswith("genre:fiction") for t in tags)
        # the publisher's subjects are all still there (an EPUB keeps tags in dc:subject too,
        # so the tags' leaves join them: book_metadata's keyword slot, not the regrouping)
        row = host.db().execute("SELECT subjects FROM books WHERE rel_path=?", (rel,)).fetchone()
        assert set(subjects) <= set(json.loads(row["subjects"]))
        assert client.post("/api/books/genres/regroup", json={}).status_code == 400
        assert client.get("/api/books/genres/status").get_json()["view"] is not None
    finally:
        client.post("/api/delete", json={"filename": rel, "permanent": True})
