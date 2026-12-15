# tagging

The only module that knows what a tag is. Everything else asks it (service or
feature) and never writes tags itself.

## Text form

```
<namespace>:<seg>[|<seg>...]     general:1girl   character:hakurei reimu   location:usa|north carolina|raleigh
```

- The namespace is the text before the first `:` when that text is a known namespace
  (setting `tagging_namespaces`, default general, artist, character, copyright, species,
  meta, people, location, genre; `general` always exists). Otherwise the whole text is a
  tag of the caller's `ns` (default `general`), colon and all: `re:zero` is `general:re:zero`.
- `|` separates levels; segments are stripped, empty ones dropped. Names keep their
  case; comparisons are case-insensitive. The canonical text always carries its
  namespace. UIs may show general tags without `general:`; the API accepts both.
- A suggestion (AI / unconfirmed) is a flag, never a marker in the text: in the API a
  tag is `{"tag": text, "confirmed": bool}`. A leading `?` (the legacy marker in old
  dc:subject / files.tags data) is read as a suggestion and dropped; it is never written.

In files a tag is the mwg-kw node path `[namespace] + segments` with `mwg-kw:Applied` =
confirmed (namespace nodes are interior, Applied False). This module owns keywords
(`keywords.py`: the tree build / parse, the flat list, the lr / digiKam paths) and
writes them as plain XMP properties through the metadata service (`metadata.write`),
whatever the file's kind: the metadata modules keep every copy in step (IPTC Keywords,
XPKeywords and the embedded packet of a picture; a song's keyword slot; a book's
subjects; a folder comic's old comic.json "tags", retired on the first write). Reading
is `metadata.read(rel, ["xmp:*"])`: a file without a sidecar answers with what its own
blocks and native slots say. While `tagging_flat_keywords` is on
(default) the confirmed leaves are also written as the flat keyword list (dc:subject
and the copies MWG keeps in step). An empty tag list clears the tree, the flat keywords
and lr / digiKam paths. Reading: the tree is the truth when the file has one; else the
lr / digiKam paths, the flat keywords and the IPTC PersonInImage names (as people: tags) are imported (nothing is written on
read).
Tags come back in the tree's order (grouped by namespace, then by level).

## Service `tagging` (trusted; `host.get_service("tagging")`, None while off)

```python
tg.namespaces() -> ["general", ...]
tg.parse(text, ns=None) -> {"ns", "path", "text"} | None
tg.format(ns, path) -> canonical text
tg.get(rel) -> [{"tag", "confirmed"}]
tg.set(rel, tags, ns=None) -> {"success", "tags", "changed", "error"?}
tg.add(rel, tags, ns=None, confirmed=True) -> same   # union; confirmed confirms a suggestion,
                                                     # a suggestion never downgrades
tg.remove(rel, tags) -> same                         # by name, confirmed or not
tg.confirm(rel, tags=None) -> same                   # None: every suggestion
tg.reject(rel, tags=None) -> same                    # drop suggestions (None: all)
tg.bulk(rels, add=None, remove=None, ns=None) -> {"success", "updated", "errors"}
tg.leaves(rel, suggestions=False) -> [leaf, ...]     # confirmed (and suggested), for captions / exports
tg.count_unconfirmed(rel_or_tags) -> int
tg.files_with(tag_text, confirmed=None) -> (sql selecting rel_path, params)
tg.files_matching(text, confirmed=None) -> (sql selecting rel_path, params)   # tag text contains `text`
tg.get_many(rels) -> {rel: [{"tag", "confirmed"}]}       # from the index, no file reads
tg.counts(rels=None) -> [{"tag", "files", "suggested"}]  # tags in use among these files, sorted
```

`tags` is a str (comma-separated), a list of str, or a list of `{"tag", "confirmed"}`;
`ns` is the namespace of entries without a known prefix (`ns="artist"` for an artist list).

## How other modules use this

Workers, imports and rules that must not depend on who asks use the service,
`tg = host.get_service("tagging")`; a user's request uses the feature,
`api = host.feature_api("tagging")` (it has `get` and the write actions; take the service
too for `parse` / `format` / `namespaces`). Both are looked up where they are used and are
None while the module is off: skip tags then.

| need | the one form |
|---|---|
| a file's tags | `tg.get(rel)` -> `[{"tag", "confirmed"}]` (filter on `confirmed` yourself) |
| leaf names (captions, a model's context) | `tg.leaves(rel)`; suggestions too: `tg.leaves(rel, suggestions=True)` |
| many files' tags | `tg.get_many(rels)` |
| inside your own SQL | `tg.files_with(tag)` / `tg.files_matching(text)` |
| change tags | `add` / `remove` / `set` / `confirm` / `reject` / `bulk` |

Nothing outside this module reads `file_tags`, dc:subject or the mwg-kw tree.

## Feature `tagging` ("Tags (write=edit)", section annotations)

Defaults as the core's `annot.tags`: write, viewers read, uploaders blocked. Actions
`get` (read), `set`, `add`, `remove`, `confirm`, `reject`, `bulk` (write), same
signatures as the service: `host.feature_api("tagging").add(rel, tags)` runs as the
requester (FeatureDenied when they may not; a file the access policies keep them from
writing raises PermissionError). User-triggered code uses the feature, workers and
imports the service; both may be None.

## Tables

- `file_tags(rel_path, tag, ns, confirmed, tkey)` mirrored: rebuilt per file on
  file.indexed / file.metadata_changed, on a sync pull, at first start; repointed on
  file.renamed, dropped on file.deleted. `tkey` is the casefolded text.
- `tag_defs(tag, description, created, updated)` state: tag definitions.

## Search

`tag:<tag>`, `-tag:`, `tagpath:<tag>` / `-tagpath:` (the tag and every tag below it;
`tagpath:location:` a whole namespace), `is:tagged`, `is:untagged`,
`is:tagunconfirmed`; free text matches tag names (`host.register_text_match`); sort key
`sort:tagcount`. Review queue `tag` (files with suggestions).

## Routes

| route | |
|---|---|
| `GET /api/tagging/file?filename=` | `{tags, namespaces, can_write}` |
| `POST /api/tagging/set\|add\|remove\|confirm\|reject` `{filename, tags, ns?, confirmed?}` | `{tags, changed}` |
| `POST /api/tagging/bulk {filenames, add?, remove?, ns?}` | a bulk job (`/api/job/<id>`) |
| `GET /api/tagging/suggest?q=&limit=` | `{tags: [{tag, files}]}` autocomplete |
| `GET /api/tagging/parse?tags=` | canonical forms |
| `GET /api/tagging/panel?filename=` | the desktop controls panel's view |
| `GET /api/tags/tree?q=&folder=&album=` | `{tree: [{name, path, count, children}], files}`; roots are namespaces (`path` "ns:") |
| `POST /api/tags/rename {from, to}`, `GET /api/tags/rename/status` | rename / move a node in every file |
| `/api/tagging/settings/...` | Settings -> Tags (tags, define, rename, delete, rewrite) |

## Web page (static/tagging.js)

- The tag box in the `editor_fields` area, bulk tag in `bulk_primary`, bulk untag in
  `bulk_more_top`; every change is saved at once.
- `window` event `cim:tags-changed` `{filename, tags}` after each saved change.
- `cim:ai-result` with `result.tags`: added to the open file as suggestions
  (`detail.applied = true`).
- `window.CIMTagging`: `load(filename)`, `add(tags, {confirmed, ns})`, `remove(tags)`,
  `confirm(tags?)`, `reject(tags?)`, `bulk(filenames, {add, remove})`, `display(text)`,
  `split(text)`, `state`.
- Review group `tag` (`registerReviewGroup`), the Tags gallery view (tag_browser.js).

The desktop app draws the declared controls panel `tagging_editor`, the tile badge
`tag_suggestions` and Settings -> Tags.

## Settings

`tagging_namespaces` (rows of `{name}`), `tagging_flat_keywords` (toggle). The AI
action target `tags` adds an action's `tags` (or the vision LLM's answer to its prompt)
as suggestions.

## With the module off

The core and every other module ask `get_service("tagging")` / `feature_api("tagging")`,
get None and skip tags (upload metadata tags are dropped, nothing is written in their
place); the keywords already in the files (dc:subject, the mwg-kw tree, the lr / digiKam
paths) are carried over verbatim by every sidecar rewrite (tests/test_tagging_off.py).
