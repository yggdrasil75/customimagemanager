"""! @file
@brief tags.py, the pure tag rules: the text form, namespaces, case-insensitive
identity, the merges, the keyword-contract tree, the import rules, the flat leaves,
the hierarchy-aware move and the sort key."""
from modules.tagging import tags as T

NS = list(T.DEFAULT_NAMESPACES)


def _texts(records):
    return [(r["text"], r["confirmed"]) for r in records]


def test_parse_namespaces_and_segments():
    assert T.parse("cat", NS) == {"ns": "general", "path": ["cat"], "text": "general:cat"}
    assert T.parse(" Character : Hakurei Reimu ", NS)["text"] == "character:Hakurei Reimu"
    p = T.parse("location:usa| north carolina ||raleigh", NS)
    assert p["path"] == ["usa", "north carolina", "raleigh"]
    assert p["text"] == "location:usa|north carolina|raleigh"
    # only a known namespace counts; the rest keeps its colon
    assert T.parse("re:zero", NS)["text"] == "general:re:zero"
    assert T.parse("general:meta:x", NS)["text"] == "general:meta:x"
    # the caller's default namespace for text without a known prefix
    assert T.parse("ann", NS, ns="artist")["text"] == "artist:ann"
    assert T.parse("character:x", NS, ns="artist")["text"] == "character:x"
    assert T.parse("ann", NS, ns="nope")["text"] == "general:ann"
    assert T.parse("", NS) is None and T.parse("artist:", NS) is None and T.parse(" | ", NS) is None
    # canonical text parses back to itself
    for t in ("general:re:zero", "location:usa|nc", "character:Hakurei Reimu"):
        assert T.parse(t, NS)["text"] == t
    assert T.format_tag("artist", ["a", "b"]) == "artist:a|b"


def test_namespace_setting_is_cleaned():
    assert T.clean_namespaces("artist, ,Artist,bad:x,people") == ["general", "artist", "people"]
    assert T.clean_namespaces([{"name": "Studio"}, "general"]) == ["general", "Studio"]
    assert T.clean_namespaces(None) == ["general"]
    # a configured spelling is kept, matched case-insensitively
    assert T.parse("studio:ghibli", ["general", "Studio"])["text"] == "Studio:ghibli"


def test_identity_display_and_sort():
    assert T.key("General:Cat") == T.key("general:cat")
    assert T.display("general:cat", NS) == "cat"
    assert T.display("general:meta:x", NS) == "general:meta:x"     # would read as meta:x
    assert T.display("artist:ann", NS) == "artist:ann"
    names = ["general:b", "general:B", "general:a", "artist:z"]
    assert sorted(names, key=T.sort_key) == ["artist:z", "general:a", "general:B", "general:b"]


def test_coerce_inputs():
    got = T.coerce("cat, Cat ,dog", NS)
    assert _texts(got) == [("general:cat", True), ("general:dog", True)]
    got = T.coerce([{"tag": "a", "confirmed": False}, "b", {"tag": "artist:c"}], NS, confirmed=True)
    assert _texts(got) == [("general:a", False), ("general:b", True), ("artist:c", True)]
    # the legacy "?" marker means a suggestion and never survives
    assert _texts(T.coerce(["?dog"], NS)) == [("general:dog", False)]
    assert _texts(T.coerce("x", NS, ns="artist", confirmed=False)) == [("artist:x", False)]
    assert T.coerce(None, NS) == [] and T.coerce("", NS) == []


def test_merges():
    cur = T.coerce([{"tag": "cat"}, {"tag": "dog", "confirmed": False}], NS)
    # a confirmed tag confirms a suggestion; a suggestion never downgrades
    got = T.union(cur, T.coerce([{"tag": "DOG"}, {"tag": "cat", "confirmed": False}, "bird"], NS))
    assert _texts(got) == [("general:cat", True), ("general:dog", True), ("general:bird", True)]
    assert _texts(T.remove(got, T.coerce("CAT", NS))) == [("general:dog", True), ("general:bird", True)]
    cur = T.coerce([{"tag": "a"}, {"tag": "b", "confirmed": False}, {"tag": "c", "confirmed": False}], NS)
    assert _texts(T.confirm(cur, T.coerce("b", NS))) == [("general:a", True), ("general:b", True),
                                                         ("general:c", False)]
    assert all(r["confirmed"] for r in T.confirm(cur))
    assert _texts(T.reject(cur, T.coerce("b", NS))) == [("general:a", True), ("general:c", False)]
    assert _texts(T.reject(cur)) == [("general:a", True)]
    assert _texts(T.reject(cur, T.coerce("a", NS))) == _texts(cur)        # confirmed stays


def test_tree_round_trip():
    recs = T.coerce([{"tag": "cat"}, {"tag": "location:usa|nc"}, {"tag": "maybe", "confirmed": False}], NS)
    tree = T.to_tree(recs)
    assert tree == [{"path": ["general", "cat"], "applied": True},
                    {"path": ["location", "usa", "nc"], "applied": True},
                    {"path": ["general", "maybe"], "applied": False}]
    assert _texts(T.from_tree(tree, NS)) == _texts(recs)
    # a tree written by another tool: no namespace root -> general + every segment
    got = T.from_tree([{"path": ["Places", "USA"], "applied": True}, {"path": ["people"], "applied": True},
                       {"path": ["a|b"], "applied": True}], NS)
    assert _texts(got) == [("general:Places|USA", True), ("general:people", True), ("general:a/b", True)]


def test_import_rules():
    tree_file = {"has_tree": True, "tree": [{"path": ["general", "cat"], "applied": False}],
                 "keywords": ["dog"], "hierarchies": [["x", "y"]]}
    assert _texts(T.from_read(tree_file, NS)) == [("general:cat", False)]      # the tree wins
    legacy = {"has_tree": False, "tree": [],
              "keywords": ["nc", "?dog", "artist:ann", "re:zero", "NC"],
              "hierarchies": [["location", "usa", "nc"], ["places", "france"]]}
    assert _texts(T.from_read(legacy, NS)) == [
        ("location:usa|nc", True), ("general:places|france", True),
        ("general:dog", False), ("artist:ann", True), ("general:re:zero", True)]
    assert T.from_read({}, NS) == []


def test_leaves_and_write_args():
    recs = T.coerce([{"tag": "cat"}, {"tag": "location:usa|NC"}, {"tag": "location:x|nc"},
                     {"tag": "s", "confirmed": False}], NS)
    assert T.leaves(recs) == ["cat", "NC"]
    a = T.write_args(recs, flat=True)
    assert a["keywords"] == ["cat", "NC"] and a["hierarchies"] is None and len(a["tree"]) == 4
    assert T.write_args(recs, flat=False)["keywords"] is None
    assert T.write_args([], flat=False) == {"tree": [], "keywords": [], "hierarchies": []}


def test_move_is_hierarchy_aware():
    recs = T.coerce(["location:usa", "location:usa|nc", "location:usab", "cat"], NS)
    got, changed = T.move(recs, ["location", "usa"], ["location", "united states"], NS)
    assert changed
    assert [r["text"] for r in got] == ["location:united states", "location:united states|nc",
                                        "location:usab", "general:cat"]
    # a whole namespace moves under another tag; a node merges into an existing tag
    got, _ = T.move(T.coerce(["artist:ann", "general:artists|ann"], NS), ["artist"], ["general", "artists"], NS)
    assert [r["text"] for r in got] == ["general:artists|ann"]
    # case-insensitive match, a case-only rename
    got, changed = T.move(T.coerce(["location:USA|nc"], NS), ["location", "usa"], ["location", "Usa"], NS)
    assert changed and got[0]["text"] == "location:Usa|nc"
    _, changed = T.move(recs, ["genre", "x"], ["genre", "y"], NS)
    assert not changed


def test_nodes():
    assert T.parse_node("location:", NS) == ["location"]
    assert T.parse_node('"location:usa|north carolina"', NS) == ["location", "usa", "north carolina"]
    assert T.parse_node("cat", NS) == ["general", "cat"]
    assert T.parse_node("", NS) is None
    assert T.node_text(["location"]) == "location:" and T.node_text(["location", "usa"]) == "location:usa"
    assert T.under(["location", "USA", "nc"], ["location", "usa"])
    assert not T.under(["location", "usab"], ["location", "usa"])


def test_tree_order_matches_the_written_tree():
    recs = T.coerce(["cat", "location:usa|nc", "location:usa", "maybe", "artist:a", "location:fr"], NS)
    assert [r["text"] for r in T.tree_order(recs)] == [
        "general:cat", "general:maybe", "location:usa", "location:usa|nc", "location:fr", "artist:a"]


def test_people_shown_import_as_people_tags():
    legacy = {"has_tree": False, "tree": [], "keywords": ["cat"], "hierarchies": []}
    got = _texts(T.from_read(legacy, NS, persons=["Ann Lee", " ", "Bo"]))
    assert ("people:Ann Lee", True) in got and ("people:Bo", True) in got and ("general:cat", True) in got
    assert len(got) == 3
    # once the file carries a tree, the tree alone is the truth
    tree_file = {"has_tree": True, "tree": [{"path": ["general", "cat"], "applied": True}]}
    assert _texts(T.from_read(tree_file, NS, persons=["Ann Lee"])) == [("general:cat", True)]
