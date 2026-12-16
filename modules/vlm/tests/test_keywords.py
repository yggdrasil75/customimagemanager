"""! @file
@brief vlm keywords: a tag answer from a small model is cleaned before it becomes tags
(sentences and junk dropped, "X and Y" split, BlueSky split, runs trimmed)."""
import pytest

from modules.vlm import client, keywords as kw


@pytest.mark.parametrize("raw,want", [
    ("Red Car", "red car"),
    ("BlueSky", "blue sky"),
    ("iPhone", "iphone"),
    ("long_hair", "long hair"),
    ("1girl", "1girl"),
    ("well-lit", "well-lit"),
    ("cats and dogs", ["cats", "dogs"]),
    ("black and white", "black and white"),
    ("  Sunset!! ", "sunset"),
    ("the girl is standing in a field", None),     # a sentence
    ("well-lit room", None),                        # three words with the hyphen's parts
    ("a dog", None),                                # one-letter word
    ("2024 holiday", None),                         # leading year
    ("tags", None),
    ("--", None),
])
def test_normalize(raw, want):
    assert kw.normalize(raw) == want


def test_max_words_zero_is_no_limit():
    assert kw.normalize("girl standing in a field", max_words=0) is None      # "a" still fails
    assert kw.normalize("girl standing in the field", max_words=0) == "girl standing in the field"


def test_clean_dedupes_splits_and_trims_runs():
    raw = ["Dog", "dog", "cats and dogs", "red car", "red door", "red wall", "Here are the tags for this image"]
    tags, rejected = kw.clean(raw, max_shared_leaders=2)
    assert tags == ["dog", "cats", "dogs", "red car", "red door"]
    assert rejected == ["Here are the tags for this image"]


@pytest.mark.parametrize("text,want", [
    ('["sky", "Tree"]', ["sky", "Tree"]),
    ('Sure! ```json\n{"Keywords": ["sky", "tree"]}\n```', ["sky", "tree"]),
    ('[{"tag": "sky"}, "tree"]', ["sky", "tree"]),
    ("- sky\n- tree\n1. grass", ["sky", "tree", "grass"]),
    ("sky, tree; grass", ["sky", " tree", " grass"]),
])
def test_split_answer(text, want):
    assert kw.split_answer(text) == want


def test_parse_cleans_tags(monkeypatch):
    class Host:
        config = {"vlm_tag_max_words": 2}
    monkeypatch.setattr(client, "HOST", Host())
    tags, flags = client.parse("tags", {"content": "Sunset, BlueSky, red and orange, "
                                                   "the sun is setting behind the mountains today"})
    assert tags == ["sunset", "blue sky", "red", "orange"] and flags == ["sentence in tags"]
    tags, flags = client.parse("tags", {"content": "This image shows a dog sitting on the grass."})
    assert tags == [] and "empty" in flags                          # flagged: the confirming model can fix it
    Host.config["vlm_tag_max_words"] = -1
    assert client.parse("tags", {"content": "Sunset, BlueSky"})[0] == ["Sunset", "BlueSky"]


# -- booru style -------------------------------------------------------------------
@pytest.mark.parametrize("raw,want", [
    ("1girl", "1girl"),
    ("long_hair", "long hair"),
    ("Looking at viewer", "looking at viewer"),
    ("hair between eyes", "hair between eyes"),
    ("1990s (style)", "1990s (style)"),
    ("saber_(fate)", "saber (fate)"),
    (r"saber \(fate\)", "saber (fate)"),
    ("(long hair:1.2)", "long hair"),
    (":d", ":d"),
    ("black and white", "black and white"),
    ("v", "v"),
    ("solo.", "solo"),
    ('"smile"', "smile"),
    ("the girl is standing in a field of flowers", None),
    ("tags", None),
    ("I see", None),
    ("i-pin", "i-pin"),
])
def test_normalize_booru(raw, want):
    assert kw.normalize_booru(raw) == want


def test_booru_keeps_runs_and_conjunctions():
    raw = ["black hair", "black eyes", "black dress", "black gloves", "black ribbon", "black thighhighs",
           "red and black dress", "black hair"]
    tags, rejected = kw.clean(raw, max_words=5, style="booru")
    assert tags == raw[:7] and rejected == []


@pytest.mark.parametrize("prompt,setting,want", [
    ("Generate a comma-separated list of Danbooru-style tags", "auto", "booru"),
    ("e621 tags please", "auto", "booru"),
    ("List concise lowercase tags", "auto", "plain"),
    ("List concise lowercase tags", "booru", "booru"),
    ("Danbooru tags", "plain", "plain"),
])
def test_style_for(prompt, setting, want):
    assert kw.style_for(prompt, setting) == want


def test_parse_picks_the_style_from_the_prompt(monkeypatch):
    class Host:
        config = {"vlm_tag_max_words": 2, "vlm_tag_style": "auto"}
    monkeypatch.setattr(client, "HOST", Host())
    answer = {"content": "1girl, solo, long_hair, looking at viewer, black and white, 1990s (style)"}
    booru, _ = client.parse("tags", answer, prompt="Danbooru-style tags for this image")
    assert booru == ["1girl", "solo", "long hair", "looking at viewer", "black and white", "1990s (style)"]
    plain, _ = client.parse("tags", answer, prompt="List concise lowercase tags")
    assert plain == ["1girl", "solo", "long hair", "black and white"]


def test_natural_tags_action_is_offered_once():
    from modules.vlm import actions
    old = [a for a in actions.DEFAULT_ACTIONS if a["id"] != "6"]       # a list saved before it existed
    acts, offered = actions.offer_new_defaults(old, [])
    assert [a["name"] for a in acts if a["target"] == "tags"] == ["Booru Tags", "Natural Tags"]
    assert kw.style_for(acts[-1]["prompt"]) == "plain"
    # deleted afterwards: not brought back
    assert actions.offer_new_defaults(old, offered) == (old, offered)
    # a fresh install already has it: not doubled
    assert actions.offer_new_defaults(actions.DEFAULT_ACTIONS, [])[0] == actions.DEFAULT_ACTIONS


def test_hierarchical_tags_keep_namespace_and_levels():
    ns = ["general", "character", "location"]
    tags, rejected = kw.clean(["Character:Garfield", "location:USA|North Carolina", "Tags: dog",
                               "re:zero", "character:jon and liz", "character:the cat is sleeping on it"],
                              namespaces=ns)
    assert tags == ["character:garfield", "location:usa|north carolina", "dog", "rezero",
                    "character:jon", "character:liz"]
    assert rejected == ["character:the cat is sleeping on it"]
    # tagging off: any one-word prefix is a namespace
    assert kw.clean(["character:garfield", "re:zero"])[0] == ["character:garfield", "re:zero"]
    # booru: qualifiers and ":d" stay what they are
    assert kw.clean(["character:garfield_(cat)", ":d", "location:usa|ohio"], max_words=5, style="booru",
                    namespaces=ns)[0] == ["character:garfield (cat)", ":d", "location:usa|ohio"]


def test_tag_prompt_names_the_namespaces(monkeypatch):
    class Tagging:
        def namespaces(self):
            return ["general", "character", "people", "location"]

    class H:
        config = {"vlm_tag_max_words": 2}

        def get_service(self, name):
            return Tagging() if name == "tagging" else None
    monkeypatch.setattr(client, "HOST", H())
    hint = client.tag_hint()
    assert "character:garfield" in hint and "Namespaces: character, location." in hint
    assert client.parse("tags", {"content": "character:Garfield, cat"})[0] == ["character:garfield", "cat"]
    H.config["vlm_tag_hierarchy"] = False
    assert client.tag_hint() == ""