"""! @file
@brief Tag normalization for chat-model answers: a small or confused model answers a
tag prompt with sentences, "red and blue", "BlueSky", "tags: ..." and duplicates.

Hierarchical tags (the tagging module's "namespace:level|level" form, e.g.
"character:garfield", "location:usa|ohio") keep their namespace and levels; each level
is cleaned on its own (split_hierarchy / normalize_hierarchical).

normalize() turns one raw entry into a tag (or two, for "X and Y"), or rejects it;
clean() runs a whole answer through it in generation order, de-duplicates, and trims
runs of tags that share a leading word ("red car", "red door", "red wall", ...).

Booru-style answers (Danbooru / e621 tags) follow their own rules: normalize_booru()
keeps what a booru tag is made of - "1girl", "1990s (style)", "saber (fate)", ":d",
"looking at viewer", "black and white", long runs of "black ..." / "holding ..." - and
only drops sentences, prompt-weight syntax and junk. Underscores become spaces, as
for the tags the booru metadata sources import.
"""
import json
import re
from collections import Counter

_NON_ASCII = re.compile(r"[^\x00-\x7F]")
_NON_WORD = re.compile(r"[^\w\s-]")
_UNDERSCORES = re.compile(r"_")
_MULTI_SPACE = re.compile(r"\s+")
_MULTI_HYPHEN = re.compile(r"-+")
_HYPHEN_TOKEN = re.compile(r"^\w+-\w+$")
_LEADING_DIGITS = re.compile(r"^\d{3,}")
_MD_FENCE = re.compile(r"```\w*")
_MD_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_BOORU_JUNK = re.compile(r"[\"`\[\]{}#@|\\]")
_BOORU_WEIGHT = re.compile(r"^\((.+?)(?::\s*[\d.]+)?\)$")         # SD prompt syntax "(long hair:1.2)"
_BOORU_QUALIFIER = re.compile(r"\s*\([^)]*\)$")                   # "saber (fate)" counts as one word
_TRAILING_PERIOD = re.compile(r"(?<=\w)\.+$")
_BOORU_PROMPT = re.compile(r"booru|e621|\bwd14\b", re.I)
## @brief A namespace prefix: "character:" (one word, a letter first; ":d" is a booru tag).
_NS_HEAD = re.compile(r"^([A-Za-z][\w-]{0,31})\s*:\s*(?=\S)")

## @brief Booru tags run longer than plain ones ("hair between eyes", "looking back at viewer").
BOORU_MAX_WORDS = 5
STYLES = ("auto", "plain", "booru")

_SHORT_WORD_ALLOWED = frozenset(("x", "u"))
_CONJUNCTIONS = frozenset(("and", "or"))

## @brief Words that only ever reach a tag when the model talks about its answer
## ("I see a dog"). Compared lowercased, so "i" is the pronoun.
BANNED_WORDS = frozenset(("tag", "tags", "keyword", "keywords", "json", "i"))

## @brief "X and Y" phrases that are one thing, not two tags.
AND_EXCEPTIONS = frozenset((
    "research and development", "swings and roundabouts", "compare and contrast",
    "stresses and strains", "checks and balances", "highways and byways", "whys and wherefores",
    "first and foremost", "trouble and strife", "comings and goings", "facts and figures",
    "hustle and bustle", "sticks and stones", "carrot and stick", "twists and turns",
    "willing and able", "husband and wife", "bright and early", "tried and tested",
    "rough and tumble", "toil and trouble", "toing and froing", "bread and butter",
    "airs and graces", "heaven and hell", "part and parcel", "salt and pepper", "chop and change",
    "high and mighty", "black and white", "belt and braces", "cheap and nasty", "spit and polish",
    "done and dusted", "bits and pieces", "aches and pains", "dead and buried", "pure and simple",
    "read and write", "black and blue", "doom and gloom", "tried and true", "safe and sound",
    "spick and span", "life and death", "back and forth", "cut and thrust", "all and sundry",
    "stop and start", "bacon and eggs", "rise and fall", "night and day", "law and order",
    "pros and cons", "nice and easy", "rock and roll", "hard and fast", "free and easy",
    "out and about", "huff and puff", "wear and tear", "ups and downs", "up and coming",
    "give and take", "pots and pans", "such and such", "lo and behold", "day and night",
    "push and pull", "cut and dried", "ins and outs", "home and dry", "man and wife",
    "hit and miss", "touch and go", "down and out", "nip and tuck", "high and dry", "cut and run",
    "up and down", "come and go", "out and out", "to and fro", "off and on", "on and off",
))


def split_on_internal_capital(word):
    """! @brief Split a word on a capital after the 4th character: BlueSky -> Blue Sky
    (iPhone, McDonald stay whole)."""
    if len(word) <= 4:
        return word
    for i in range(4, len(word)):
        if word[i].isupper():
            return word[:i] + " " + word[i:]
    return word


def normalize(keyword, max_words=2, banned=BANNED_WORDS, latin_only=False):
    """! @brief One raw entry -> a tag (str), two tags ("X and Y" -> [X, Y]) or None (rejected).
    @param max_words  more words than this is a phrase or a sentence, not a tag
                      ("X and Y" may have one more); 0 = no limit.
    @param latin_only drop non-ASCII characters (off: the UI is translated, tags may be too).
    """
    words = []
    for word in str(keyword).strip().split():
        words.extend(split_on_internal_capital(word).split())
    keyword = " ".join(words).lower()
    if latin_only:
        keyword = _NON_ASCII.sub("", keyword)
    keyword = _NON_WORD.sub("", keyword)
    keyword = _UNDERSCORES.sub(" ", keyword)
    keyword = _MULTI_SPACE.sub(" ", keyword).strip()
    keyword = _MULTI_HYPHEN.sub("-", keyword)
    if not keyword:
        return None
    tokens = keyword.split()
    if any(t in banned for t in tokens):
        return None

    # hyphenated words count as their parts ("well-lit room" is three words)
    words, hyphenated = [], False
    for token in tokens:
        if "-" in token:
            if not _HYPHEN_TOKEN.match(token):
                return None
            hyphenated = True
            words.extend(token.split("-"))
        else:
            words.append(token)

    conjoined = len(words) == 3 and words[1] in _CONJUNCTIONS
    if max_words and len(words) > max_words + (1 if conjoined else 0):
        return None
    if _LEADING_DIGITS.match(words[0]):
        return None
    if any(len(w) < 2 and w not in _SHORT_WORD_ALLOWED for w in words):
        return None
    if conjoined and not hyphenated and " ".join(words) not in AND_EXCEPTIONS:
        return [words[0], words[2]]
    return " ".join(tokens)


def normalize_booru(keyword, max_words=BOORU_MAX_WORDS, banned=BANNED_WORDS):
    """! @brief One raw entry of a booru-style answer -> a tag, or None (rejected).
    @param max_words  words before a "(qualifier)"; more is a sentence. 0 = no limit.
    """
    t = str(keyword).strip().lower().replace("_", " ")
    m = _BOORU_WEIGHT.match(t)
    if m and ":" in t:
        t = m.group(1)
    t = _BOORU_JUNK.sub("", t)
    t = _MULTI_SPACE.sub(" ", t).strip()
    t = _TRAILING_PERIOD.sub("", t)
    if not t:
        return None
    words = _BOORU_QUALIFIER.sub("", t).split()
    if any(w in banned for w in words):
        return None
    if max_words and len(words) > max_words:
        return None
    return t


def style_for(prompt, setting="auto"):
    """! @brief "booru" or "plain": the setting, or with "auto" whether the prompt asks
    for booru tags (Danbooru / Gelbooru / e621 / WD14)."""
    if setting in ("plain", "booru"):
        return setting
    return "booru" if _BOORU_PROMPT.search(prompt or "") else "plain"


def limit_shared_leaders(tags, max_run):
    """! @brief Keep the first `max_run` multi-word tags per leading word, in order (the
    model gives its surest tags first). A bare "red" is never trimmed.
    @return (kept, dropped)."""
    if not max_run:
        return list(tags), []
    seen = Counter()
    kept, dropped = [], []
    for tag in tags:
        words = tag.split()
        seen[words[0]] += 1
        (dropped if len(words) > 1 and seen[words[0]] > max_run else kept).append(tag)
    return kept, dropped


def split_answer(text):
    """! @brief A tag answer -> its raw entries: a JSON list (or {"tags"/"keywords": [...]}),
    possibly fenced or inside prose, else a comma / newline / semicolon list ("- " bullets ok)."""
    if isinstance(text, (list, tuple)):
        return list(text)
    text = str(text or "")
    for opener, closer in (("[", "]"), ("{", "}")):
        i, j = text.find(opener), text.rfind(closer)
        if i == -1 or j <= i:
            continue
        try:
            val = json.loads(text[i:j + 1])
        except ValueError:
            continue
        if isinstance(val, dict):
            val = next((v for k, v in val.items() if str(k).lower() in ("tags", "keywords")), None)
        if isinstance(val, list):
            return [(v.get("tag") or v.get("name") or "") if isinstance(v, dict) else v for v in val]
    return [_MD_BULLET.sub("", t) for t in re.split(r"[,\n;]", _MD_FENCE.sub("", text))]


def split_hierarchy(raw, namespaces=None, banned=BANNED_WORDS):
    """! @brief A hierarchical tag's parts: "character:garfield" -> ("character", ["garfield"]),
    "location:usa|ohio" -> ("location", ["usa", "ohio"]) (the tagging module's text form).
    @param namespaces  the namespaces a prefix may name (the tagging module's); None = any
                       single word. An unknown prefix stays part of the text ("re:zero").
    A prefix that is a banned word ("Tags: dog") is the model talking and is dropped.
    @return (namespace or "", [segment, ...])."""
    text = str(raw).strip()
    m = _NS_HEAD.match(text)
    ns = ""
    if m:
        head = m.group(1).lower()
        if head in banned:
            text = text[m.end():]
        elif namespaces is None or head in {str(n).casefold() for n in namespaces}:
            ns, text = head, text[m.end():]
    return ns, [p.strip() for p in text.split("|") if p.strip()]


def normalize_hierarchical(raw, one, namespaces=None, banned=BANNED_WORDS):
    """! @brief normalize() / normalize_booru() (`one`) for a tag that may carry a namespace
    and "|" levels: each level is cleaned on its own (the word limit is per level), the
    namespace is kept. A plain tag goes through `one` unchanged.
    @return a tag, a list of tags ("ns:X and Y" -> two tags) or None (rejected)."""
    ns, segs = split_hierarchy(raw, namespaces, banned)
    if not segs:
        return None
    if not ns and len(segs) == 1:
        return one(segs[0])
    path = []
    for i, seg in enumerate(segs):
        out = one(seg)
        if out is None:
            return None
        if isinstance(out, list) and i < len(segs) - 1:
            out = " and ".join(out)          # a parent level stays one level
        path.append(out)
    prefix = ns + ":" if ns else ""
    parents = "|".join(path[:-1]) + "|" if len(path) > 1 else ""
    leaves = path[-1] if isinstance(path[-1], list) else [path[-1]]
    tags = [prefix + parents + leaf for leaf in leaves]
    return tags if len(tags) > 1 else tags[0]


def clean(entries, max_words=2, max_shared_leaders=5, banned=BANNED_WORDS, style="plain", namespaces=None):
    """! @brief Raw entries -> (tags, rejected): normalized, de-duplicated, in order.
    `rejected` holds the raw entries normalize() refused (sentences, junk).
    style "booru": normalize_booru() and no leader trimming ("black hair", "black eyes",
    "black thighhighs", ... are all real tags).
    Hierarchical tags keep their namespace and levels ("character:garfield",
    "location:usa|ohio"); `namespaces` limits which prefixes count (split_hierarchy)."""
    if style == "booru":
        max_shared_leaders = 0
        one = lambda t: normalize_booru(t, max_words=max_words, banned=banned)
    else:
        one = lambda t: normalize(t, max_words=max_words, banned=banned)
    tags, rejected, seen = [], [], set()
    for raw in entries:
        if not str(raw).strip():
            continue
        out = normalize_hierarchical(raw, one, namespaces, banned)
        if out is None:
            rejected.append(str(raw).strip())
            continue
        for t in out if isinstance(out, list) else [out]:
            if t not in seen:
                seen.add(t)
                tags.append(t)
    tags, _ = limit_shared_leaders(tags, max_shared_leaders)
    return tags, rejected