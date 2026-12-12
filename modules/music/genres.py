"""! @file
@brief Genre values and the genre tree: the pure half of genre regrouping. No app
imports, no I/O except reading the module's bundled genre_tree.json. The music and
books modules each ship this file (modules share no code, see modules/README.md);
keep the two copies identical (the books tests check it).

A song's genre field holds several genres ("Hard Rock; Power Ballad": split on ";" and
NUL, never on "," or "/", which real genre names contain: "Folk, World, & Country",
"Hip-Hop/Rap"). The tree (genre_tree.json, plus the user's overrides from Settings)
says where each genre sits: "Power Ballad" -> Rock / Soft Rock / Power Ballad. Names are
matched loosely (case, accents, spaces, hyphens, "&" / "and" ignored: "hip hop" is
"Hip-Hop"), and aliases map other spellings onto a tree name ("DnB" -> "Drum and Bass").

GenreMap keeps the tree as parent links, so an override that moves a genre moves its
whole subtree: {"name": "Grunge", "path": "Rock|Grunge"} makes Grunge a child of Rock.
"""
import json
import os
import re
import unicodedata

## @brief The bundled tree and aliases (see the file's _comment).
TREE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "genre_tree.json")
## @brief Separator of the genre field's values when it is kept as one text.
JOIN = "; "
## @brief Separator of a genre path (the tagging module's level separator).
PATH_SEP = "|"
_SPLIT = re.compile(r"[;\0]")
_MAX_DEPTH = 12


def split_genres(value):
    """! @brief A genre field (text, or a list of texts) as a list of names: split on ";"
    and NUL, stripped, empty ones dropped, de-duplicated by key, order kept."""
    out, seen = [], set()
    for v in value if isinstance(value, (list, tuple)) else [value]:
        for g in _SPLIT.split(str(v or "")):
            g = g.strip()
            k = key(g)
            if g and k and k not in seen:
                seen.add(k)
                out.append(g)
    return out


def join_genres(names):
    """! @brief Genre names as one text for the music table ("Rock; Pop")."""
    return JOIN.join(split_genres(names))


def key(name):
    """! @brief A genre name's match key: accents dropped, "&" read as "and", lower-case,
    letters and digits only ("Hip-Hop", "hip hop" and "HipHop" all give "hiphop")."""
    t = unicodedata.normalize("NFKD", str(name or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower().replace("&", " and ")
    return re.sub(r"[^0-9a-z]+", "", t)


def parse_path(text):
    """! @brief "Rock|Hard Rock" (or a list) as ["Rock", "Hard Rock"], empty segments dropped."""
    segs = text if isinstance(text, (list, tuple)) else str(text or "").split(PATH_SEP)
    return [str(s).strip() for s in segs if str(s or "").strip()]


def load_tree(path=TREE_FILE):
    """! @brief The bundled tree file as (tree, aliases); ({}, {}) when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}, {}
    return data.get("tree") or {}, data.get("aliases") or {}


class GenreMap:
    """! @brief Where each genre sits: the tree as parent links, aliases and overrides."""

    def __init__(self, tree=None, aliases=None, overrides=()):
        """! @brief Build from a nested tree ({name: {child: [...]}} / [leaf, ...]), an
        alias table ({other spelling: tree name}) and override rows ([{"name", "path"}],
        applied last: they add nodes, move nodes with their subtrees and add aliases)."""
        self.names, self.parent, self.alias = {}, {}, {}
        self._add_tree(tree or {}, None)
        for a, target in (aliases or {}).items():
            ka, kt = key(a), key(target)
            if ka and kt and ka != kt:
                self.alias[ka] = kt
        for row in overrides or ():
            self.override((row or {}).get("name"), (row or {}).get("path"))

    def _add_tree(self, node, parent_key):
        """! @brief Add a nested tree level under `parent_key` (None: the top)."""
        items = node.items() if isinstance(node, dict) else [(n, []) for n in node or []]
        for name, children in items:
            k = key(name)
            if not k:
                continue
            self.names.setdefault(k, str(name).strip())
            self.parent[k] = parent_key
            self._add_tree(children, k)

    def override(self, name, path):
        """! @brief One override row: `name` sits at `path` ("Rock|Grunge"). Missing
        ancestors are added; the path's last node is (re)placed under its parent, with
        its subtree; a `name` other than that last node becomes its alias."""
        segs = parse_path(path)
        if not segs:
            return
        prev = None
        for i, seg in enumerate(segs):
            k = key(seg)
            if not k:
                return
            last = i == len(segs) - 1
            if last:
                self.alias.pop(k, None)           # a tree name, not someone's alias any more
            if k not in self.names or last:      # an existing ancestor stays where it is
                if self._is_ancestor(k, prev):
                    return                        # would make a loop: ignore the row
                self.names[k] = seg
                self.parent[k] = prev
            prev = k
        kn = key(name)
        if kn and kn != prev:
            self.alias[kn] = prev

    def _is_ancestor(self, k, of):
        """! @brief True when `k` is `of` or one of its ancestors."""
        seen = 0
        while of is not None and seen < _MAX_DEPTH:
            if of == k:
                return True
            of, seen = self.parent.get(of), seen + 1
        return False

    def resolve(self, name):
        """! @brief The tree key a genre name means (through aliases), None when unknown."""
        k = key(name)
        k = self.alias.get(k, k)
        return k if k in self.names else None

    def path(self, name):
        """! @brief The canonical path of a genre name (["Rock", "Soft Rock", "Power Ballad"]),
        None when the tree does not know it."""
        k = self.resolve(name)
        if k is None:
            return None
        out, seen = [], set()
        while k is not None and k not in seen and len(out) < _MAX_DEPTH:
            seen.add(k)
            out.append(self.names[k])
            k = self.parent.get(k)
        return out[::-1]

    def canonical(self, name):
        """! @brief The tree's spelling of a genre name, the name itself (stripped) when unknown."""
        k = self.resolve(name)
        return self.names[k] if k else str(name or "").strip()

    def regroup(self, values):
        """! @brief A song's genre values regrouped.
        @return {"names": canonical names (de-duplicated, order kept),
                 "paths": [path, ...] of the known ones,
                 "unmapped": names the tree does not know}."""
        names, paths, unmapped, seen = [], [], [], set()
        for g in split_genres(values):
            c = self.canonical(g)
            if key(c) in seen:
                continue
            seen.add(key(c))
            names.append(c)
            p = self.path(g)
            if p:
                paths.append(p)
            else:
                unmapped.append(c)
        return {"names": names, "paths": paths, "unmapped": unmapped}

    def node_path(self, name):
        """! @brief Where a genre value sits for browsing: its tree path, or [the name] at
        the top for one the tree does not know."""
        return self.path(name) or [str(name or "").strip()]

    def to_tree(self):
        """! @brief The whole tree as nested {name: {child: {...}}} (overrides applied)."""
        kids = {}
        for k, p in self.parent.items():
            kids.setdefault(p, []).append(k)

        def build(p, depth):
            """! @brief The subtree under key `p`."""
            if depth > _MAX_DEPTH:
                return {}
            return {self.names[k]: build(k, depth + 1)
                    for k in sorted(kids.get(p, []), key=lambda x: self.names[x].lower())}
        return build(None, 0)


def clean_overrides(rows):
    """! @brief The Settings rows of genre overrides as [{"name", "path"}]: rows without
    a name or a path dropped, a path tidied to "A|B|C" (the setting's validator)."""
    out = []
    for r in rows if isinstance(rows, (list, tuple)) else []:
        if not isinstance(r, dict):
            continue
        name, path = str(r.get("name") or "").strip(), parse_path(r.get("path"))
        if name and path:
            out.append({"name": name, "path": PATH_SEP.join(path)})
    return out


def like_any(names, column="genre"):
    """! @brief SQL matching rows whose genre field holds any of `names` as one of its
    values (case-insensitive, exact per value), as (clause, params); ("0", []) for none."""
    names = [str(n).strip().lower() for n in names or () if str(n or "").strip()]
    if not names:
        return "0", []
    field = f"(';' || REPLACE(REPLACE(LOWER(COALESCE({column},'')), '; ', ';'), ' ;', ';') || ';')"
    esc = [";" + n.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + ";" for n in names]
    return "(" + " OR ".join(f"{field} LIKE ? ESCAPE '\\'" for _ in esc) + ")", [f"%{e}%" for e in esc]
