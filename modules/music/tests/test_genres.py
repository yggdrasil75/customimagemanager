"""! @file
@brief Genre regrouping: the genre field's several values (read / write in a real file),
the genre tree (loose names, aliases, Settings rules that add / move / alias, loops
ignored), the bundled tree file, the regroup plan, the "music_genres" pipeline on a song
(field rewritten, genre:Rock|Hard Rock tags, flat genre tags dropped) and the Genres
browser's tree levels and filters."""
import json
import os
import shutil
import sqlite3
import time
import wave

import pytest

from modules.music import genres as gnr
from modules.music import music_identify as mid
from modules.music_metadata import audio_tags as at


@pytest.fixture(scope="module")
def gm():
    tree, aliases = gnr.load_tree()
    return gnr.GenreMap(tree, aliases)


# -- pure --------------------------------------------------------------------------------
def test_split_and_join():
    assert gnr.split_genres("Hard Rock; hard rock;Acid Rock\0Polka; ") == ["Hard Rock", "Acid Rock", "Polka"]
    # commas and slashes belong to real genre names
    assert gnr.split_genres(["Folk, World, & Country", "Hip-Hop/Rap"]) == ["Folk, World, & Country", "Hip-Hop/Rap"]
    assert gnr.join_genres(["Rock", "rock", "Pop"]) == "Rock; Pop"
    assert gnr.key("Hip-Hop") == gnr.key("hip hop") == gnr.key("HipHop")
    assert gnr.key("Rock & Roll") == gnr.key("rock and roll")
    assert gnr.key("Musique Concrète") == "musiqueconcrete"


def test_bundled_tree_is_consistent():
    with open(gnr.TREE_FILE, encoding="utf-8") as fh:
        data = json.load(fh)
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


def test_tree_paths_and_aliases(gm):
    assert gm.path("power ballad") == ["Rock", "Soft Rock", "Power Ballad"]
    assert gm.path("hard-rock") == ["Rock", "Hard Rock"]
    assert gm.path("DnB") == ["Electronic", "Drum and Bass"]
    assert gm.path("Hip Hop") == ["Hip-Hop"]
    assert gm.path("Polka") is None and gm.canonical(" Polka ") == "Polka"
    assert gm.node_path("Polka") == ["Polka"]
    r = gm.regroup("hard-rock; Power ballad; Polka; Hard Rock")
    assert r == {"names": ["Hard Rock", "Power Ballad", "Polka"],
                 "paths": [["Rock", "Hard Rock"], ["Rock", "Soft Rock", "Power Ballad"]],
                 "unmapped": ["Polka"]}


def test_overrides_add_move_alias_and_never_loop():
    tree, aliases = gnr.load_tree()
    rows = gnr.clean_overrides([
        {"name": "Grunge", "path": " Rock | Grunge "},                 # move (subtree follows)
        {"name": "Seattle Sound", "path": "Rock|Grunge"},             # another spelling
        {"name": "Polka", "path": "World|Polka"},                     # a new genre
        {"name": "", "path": "x"}, {"name": "x", "path": ""}, "junk",  # dropped
        {"name": "Rock", "path": "Rock|Grunge|Rock"},                 # would loop: ignored
    ])
    assert rows[0] == {"name": "Grunge", "path": "Rock|Grunge"} and len(rows) == 4
    m = gnr.GenreMap(tree, aliases, rows)
    assert m.path("grunge") == ["Rock", "Grunge"]
    assert m.path("seattle sound") == ["Rock", "Grunge"]
    assert m.path("polka") == ["World", "Polka"]
    assert m.path("rock") == ["Rock"]
    # moving a node takes its subtree along
    moved = gnr.GenreMap(tree, aliases, [{"name": "Soft Rock", "path": "Pop|Soft Rock"}])
    assert moved.path("power ballad") == ["Pop", "Soft Rock", "Power Ballad"]
    assert "Soft Rock" in moved.to_tree()["Pop"] and "Soft Rock" not in moved.to_tree()["Rock"]


def test_like_any_matches_whole_values():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE music (rel_path TEXT, genre TEXT)")
    db.executemany("INSERT INTO music VALUES (?, ?)", [("a", "Rock; Hard Rock"), ("b", "hard rock"),
                                                       ("c", "Hard Rock Café"), ("d", "50%_off"), ("e", "")])
    def hits(names):
        c, p = gnr.like_any(names)
        return sorted(r[0] for r in db.execute(f"SELECT rel_path FROM music WHERE {c}", p))
    assert hits(["Hard Rock"]) == ["a", "b"]
    assert hits(["rock"]) == ["a"]
    assert hits(["50%_off"]) == ["d"] and hits(["50"]) == []
    assert hits([]) == []


def test_regroup_plan(gm):
    p = mid.regroup_plan(gm, ["hard-rock", "Power ballad"], ["genre:acid rock", "genre:Polka"])
    assert p["field"] == ["Hard Rock", "Power Ballad"]
    assert p["add"] == ["genre:Rock|Hard Rock", "genre:Rock|Soft Rock|Power Ballad",
                        "genre:Rock|Psychedelic Rock|Acid Rock", "genre:Polka"]
    assert p["remove"] == ["genre:acid rock"]          # Polka has no place in the tree: kept
    assert mid.regroup_plan(gm, ["Hard Rock"], [])["field"] is None          # already tidy
    assert mid.regroup_plan(gm, ["hard-rock"], [], locked=True)["field"] is None
    assert mid.regroup_plan(gm, ["hard-rock"], [], field_mode="keep")["field"] is None
    # an empty field is filled from the song's genre tags
    assert mid.regroup_plan(gm, [], ["genre:synthpop"])["field"] == ["Synth-pop"]


# -- several genres in a real file ---------------------------------------------------------
def _wav(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    w = wave.open(path, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(8000)
    w.writeframes(b"\0\0" * 800)
    w.close()
    return path


def test_audio_file_holds_several_genres(tmp_path):
    ap = _wav(str(tmp_path / "a.wav"))
    assert at.write_audio_metadata(ap, {"genre": ["Hard Rock", "Power Ballad"]})
    got = at.read_audio_metadata(ap)
    assert got["genres"] == ["Hard Rock", "Power Ballad"] and got["genre"] == "Hard Rock; Power Ballad"
    assert at.write_audio_metadata(ap, {"genre": "Jazz;  Swing"})
    assert at.read_audio_metadata(ap)["genres"] == ["Jazz", "Swing"]
    assert at.write_audio_metadata(ap, {"genre": ""})
    got = at.read_audio_metadata(ap)
    assert got["genres"] == [] and got["genre"] == ""


# -- the pipeline on a song --------------------------------------------------------------
@pytest.fixture
def song(app, host):
    if mid.CTX.get("host") is None:
        pytest.skip("music module off")
    rel = "music/Band/Album/01 - Song.wav"
    ap = _wav(os.path.join(app.MEDIA_DIR, rel))
    assert at.write_audio_metadata(ap, {"title": "Song", "artist": "Band", "album": "Album",
                                        "genre": "hard-rock; Power ballad"})
    host.emit("file.index", rel_path=rel, abs_path=ap, force=True)
    yield rel, ap
    db = host.db()
    gone = {r[0] for t in ("files", "music", "metadata_index")
            for r in db.execute(f"SELECT DISTINCT rel_path FROM {t} WHERE rel_path LIKE 'music/%'")}
    for rel_ in gone:
        host.emit("file.deleted", rel_path=rel_)
    db.execute("DELETE FROM music WHERE rel_path LIKE 'music/%'")
    db.commit()
    shutil.rmtree(os.path.join(app.MEDIA_DIR, "music"), ignore_errors=True)


def test_genres_pipeline_regroups_a_song(host, song):
    rel, ap = song
    tg = host.get_service("tagging")
    if tg is not None:
        tg.add(rel, ["acid rock"], ns="genre")
    items = [{"rel": rel}]
    mid.run(items, mid.GENRES_PID)
    assert items[0].get("regrouped"), items[0].get("log")
    assert at.read_audio_metadata(ap)["genres"] == ["Hard Rock", "Power Ballad"]
    row = host.db().execute("SELECT genre FROM music WHERE rel_path=?", (rel,)).fetchone()
    assert row["genre"] == "Hard Rock; Power Ballad"
    if tg is not None:
        tags = [t["tag"].lower() for t in tg.get(rel)]
        assert "genre:rock|hard rock" in tags and "genre:rock|psychedelic rock|acid rock" in tags
        assert "genre:acid rock" not in tags


def test_genres_pipeline_keeps_a_locked_genre(host, song):
    rel, ap = song
    mid.lock(rel, ["genre"])
    mid.run([{"rel": rel}], mid.GENRES_PID)
    assert at.read_audio_metadata(ap)["genres"] == ["hard-rock", "Power ballad"]


# -- the Genres browser ----------------------------------------------------------------
_ROWS = [  # rel_path, album, genre
    ("glib/1.mp3", "A", "Hard Rock; Power Ballad"),
    ("glib/2.mp3", "B", "hard-rock"),
    ("glib/3.mp3", "C", "Rock"),
    ("glib/4.mp3", "D", "Polka"),
    ("glib/5.mp3", "E", ""),
]


@pytest.fixture
def glib(app):
    db = app.module_host.db()
    for rel, album, genre in _ROWS:
        db.execute("INSERT OR REPLACE INTO music(rel_path,title,artist,album,genre,duration,created,tags,mtime) "
                   "VALUES(?,?,?,?,?,?,?,?,?)", (rel, rel, "X", album, genre, 60.0, 1.0, "[]", time.time()))
    db.commit()
    yield
    db.execute("DELETE FROM music WHERE rel_path LIKE 'glib/%'")
    db.commit()


def _genres(client, **qs):
    j = client.get("/api/music/genres", query_string=qs).get_json()
    assert j["success"], j
    return {g["name"]: g for g in j["genres"]}


def test_genre_tree_levels(client, glib):
    top = _genres(client, tree=1)
    assert top["Rock"]["tracks"] == 3 and top["Rock"]["has_children"] and top["Rock"]["path"] == "Rock"
    assert top["Polka"]["tracks"] == 1 and not top["Polka"]["has_children"]
    assert top["(none)"]["tracks"] >= 1
    rock = _genres(client, tree=1, parent="Rock")
    assert rock["Hard Rock"]["tracks"] == 2 and rock["Soft Rock"]["tracks"] == 1
    assert rock["Rock"]["self"] and rock["Rock"]["tracks"] == 1          # the songs tagged just Rock
    assert "Polka" not in rock and "(none)" not in rock
    soft = _genres(client, tree=1, parent="Rock|Soft Rock")
    assert soft["Power Ballad"]["path"] == "Rock|Soft Rock|Power Ballad"
    flat = _genres(client)
    assert flat["Hard Rock"]["tracks"] == 2 and flat["Power Ballad"]["tracks"] == 1   # one row per value


def _rels(client, **qs):
    j = client.get("/api/music/songs", query_string=dict(qs, per=500)).get_json()
    assert j["success"], j
    return sorted(s["rel_path"] for s in j["songs"] if s["rel_path"].startswith("glib/"))


def test_genre_filters(client, glib):
    assert _rels(client, genre="Power Ballad") == ["glib/1.mp3"]
    assert _rels(client, genre="hard rock") == ["glib/1.mp3"]           # a value, not a key
    assert _rels(client, genre_path="Rock") == ["glib/1.mp3", "glib/2.mp3", "glib/3.mp3"]
    assert _rels(client, genre_path="Rock|Hard Rock") == ["glib/1.mp3", "glib/2.mp3"]
    assert _rels(client, genre_path="Rock", genre_exact=1) == ["glib/3.mp3"]
    assert _rels(client, genre="(none)") == ["glib/5.mp3"]
