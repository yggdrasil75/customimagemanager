# albums

Albums: named, many-to-many sets of files. An optional module (`"core": False`): with it
off the app has no album tab, route, table, update_file field, listing scope or search
token, and the album lists other programs keep in the sidecars are left as they are.

## Where the data lives

| what | where | table kind |
|---|---|---|
| membership | each member's sidecar, `mwg-coll:Collections` (one `CollectionName` per album) | `album_members(album, rel_path, added, position)`: mirrored |
| description, sort, cover choice, created | `albums(name, description, cover, created, sort)` | state |
| album-level copy for a rebuilt DB | the cover file's cim:Data `album` entry (`{name, description, sort, cover}`, a list when it covers several albums) | |
| manual position | the member's cim:Data `album_positions` (`{album: n}`) and `album_members.position` | |

The membership is the metadata package's `albums` sidecar part
(`metadata.sidecar.albums_part()`: `mwg_fields.build_collections_xml` /
`parse_collections`), which this module registers at start. The metadata package keeps the
serialization and is the one writer (`sidecar.write`, through core `update_file`); this
module mirrors what was written with an after-write hook (`albums`). A write that does
not name the albums carries the Collections bag over verbatim (CollectionURI and all).
While the module is off nothing owns the mwg-coll namespace, so `sidecar.foreign_xml`
carries the bag over verbatim on every rewrite and `read_metadata` has no `albums` key;
a sidecar rebuilt then (core `rebuild_sidecar`, a sidecar too broken to parse) keeps the
album names the metadata module salvages from the broken text.

Every membership change (`add_names`, `remove_names`, `add`, `remove`, `rename`,
`delete`) starts from the names the file's sidecar holds now (`file_names`), not from the
mirror, which may have fallen behind while the module was off; a file that can't be
read is left alone.

The tables keep the names and columns the core used, created `IF NOT EXISTS`, so a
library from before the module keeps its albums. At start the module adds columns an
older core lacked and folds the retired `files.albums` JSON cache into `album_members`
where a file has no rows yet, then blanks that column (`'[]'`); the column itself is
left in place (nothing reads it any more). At every start, in the background, the files
indexed since the last pass (files rowid above the setting `albums_backfill_rowid`; every
file the first time) and the rows whose file is no longer in the library are read again
from their sidecars (`stale`), for what happened while the module was off.

The mirror follows the files: `file.indexed` re-reads a file's Collections (keeping when
it joined each album and its position), so does a `file.metadata_changed` whose fields
name mwg-coll (an XMP patch outside the part: the XMP editor, an imported sidecar), its
rows are written through `update_file(table=..., dont_write=True)`, `file.renamed` repoints, `file.deleted` drops,
a `library.sync` pull re-reads the pulled files and fills the album data the DB lacks
from the cim:Data copies, a push writes the album data into the cover files again, and
`sidecar.rebuild` writes the membership (the mirror's plus what the broken sidecar's
text still names, `salvage`) and positions back into a rebuilt sidecar.

## Service `albums` (trusted; `host.get_service("albums")`, None while off)

```python
als.names(rel) -> [album]                      # a file's albums, in its sidecar's order (the mirror)
als.file_names(rel) -> [album] | None          # read from the sidecar now (None: unreadable)
als.get_many(rels) -> {rel: [album]}           # files in any album; no file reads
als.add_names(rel, names) -> bool              # union by name (a new name makes an album)
als.remove_names(rel, names) -> bool
als.set_names(rel, names) -> bool              # replace (writes the sidecar)
als.add(rel_paths, album) -> n                 # files into an album (created if new)
als.remove(rel_paths, album) -> n
als.exists(name) / als.get(name) -> {name, description, cover, sort, created} | None
als.all_names() -> [name]                      # no access policy
als.list() -> [{name, description, cover, count, created, sort, ...policy info}]  # the requester's
als.members(name, ordered=True, sort=None) -> [rel]      # in the album's order (or sort token's)
als.members_map() -> {album: {rel}}
als.is_member(name, rel) -> bool
als.files_in(name, column="rel_path") -> (sql, params)   # for a module's own SQL
als.files_in_any(column="rel_path") -> sql
als.files_in_albums(albums_sql, column="rel_path") -> sql  # albums_sql: the caller's subquery
als.create(name, description="", sort="", owner_hint="") -> bool
als.delete(name) / als.rename(old, new) -> n
als.set_description(name, text) / als.set_cover(name, rel) / als.set_sort(name, token)
als.reorder(name, rel_paths) -> moved | None
als.cover(name) -> rel                          # the chosen cover while a member, else the first by path
als.order(name, sort=None) -> (order_sql, params)
als.level(name) -> "owner" | "write" | "read" | None    # the requester's, from the policies
als.can_edit(name) / als.info(name) -> dict
als.register_enricher(fn(names) -> {name: note})          # a line under albums in the list
als.register_decorator(fn(rows) -> {name: {badge?, actions?}})  # a badge and row actions in the list
als.register_sort(token, label_key)                       # an album order ("-rating", "rating.ui.sort_desc")
```

A sort token is `''` (by path), `added`, `manual` or a search `sort:` key, with `-` for
descending.

## How other modules use this

`als = host.get_service("albums")`, looked up where it is used (in register() only for
register-time work: an enricher, a decorator, a sort, a route or button that exists only
with albums); None while the module is off, and then a file is in no album.

| need | the one form |
|---|---|
| a file's albums | `als.names(rel) if als is not None else []` |
| many files' albums | `als.get_many(rels)` |
| an album's files | `als.members(name, sort=...)`; every album: `als.members_map()` |
| is a file in an album | `als.is_member(name, rel)` |
| inside your own SQL | `als.files_in(name, column)` / `files_in_any(column)` / `files_in_albums(sql, column)` |
| change membership | `als.add_names(rel, names)` / `remove_names`, many files: `als.add(rels, name)` / `remove` |

Nothing outside this module reads `albums` / `album_members` or the sidecar's mwg-coll.

## Access policies

The module asks every access policy (`host.register_access_policy`) for, all optional:
`albums_clause(alias) -> (clauses, params)` (the albums a requester may see),
`album_level(name)` (the lowest answer wins; "owner" when none says otherwise),
`album_info(name) -> dict` (merged into album rows) and `album_event(event, **kw)`
(`created` with `name` and `rel_path`, `deleted` with `name`, `renamed` with `old` and
`new`). The ownership module answers the first three, album_activity listens to events.
`created` fires once, after the write that made the album committed (`flush_created`).

## Feature `tab.albums` ("Albums tab (read=view, write=create/edit)", section Gallery tabs)

Default read. Actions `list` and `of` (read), `add` and `remove` (write, the album's level
and the files' write access checked). Routes gate on it; the panels show edit actions and
forms only at write, and an album's edit actions only at its level (owner / write).

## The gallery

- Listing scope `album` (`host.register_listing_scope`): `/api/list?album=`, `/api/list_all`
  and `core.files_where(q, folder, album)` narrow to the album's members, in the album's
  own order unless the query has a `sort:` token; search providers' entries are left out.
- Search token `album:<name>` / `-album:<name>` (quote a name with spaces).
- Upload metadata `{"albums": [...]}` (and a duplicate upload's) adds the file to those
  albums through this service; ignored while the module is off.

## Routes

| route | |
|---|---|
| `GET /api/albums` | `{albums: [...]}`, the requester's, with `notes` from enrichers |
| `POST /api/albums/create {name, description?, sort?, files?}` | 409 when it exists |
| `POST /api/albums/delete {name}` / `rename {name, new_name}` | owner only |
| `POST /api/albums/add {album, files}` / `remove {album, files}` | write or owner |
| `POST /api/albums/set_cover {album, cover}` / `describe {album, description}` / `sort {album, sort}` | write or owner |
| `POST /api/albums/order {album, rel_paths}` | manual order; sort becomes `manual` |
| `POST /api/albums/of {filename}` | `{albums, all}` (only albums the requester sees) |

The ownership module adds `POST /api/albums/share` while this module is on.

## UI (panels.py)

Declared with the UI kit (`modules/ui_kit.py`), so the web page and the desktop app draw
the same thing; the module ships no script or template. Texts are under `panels.<id>.`
and the keys the views use in `locales/en.json`.

| panel / button | place | what it is |
|---|---|---|
| `albums` | `left` | the Albums tab: a filter (a context field, `q`), the New album form (posts `/api/albums/create`; hidden without write) and the list: cover, description, count and order, enrichers' notes; row actions Open (`scope={"album": name}`), Rename (`ask`) and Delete for the owner, plus what decorators add |
| `album_bar` | `scope:album` | the open album's banner over the grid: name, description, order; for an editor Edit (opens `album_edit`), Remove selected and Set cover (row actions with `needs="selection"`) and `reorder: /api/albums/order` (tiles drag to a manual order); the front end adds the `album_tools` area (shared_links, export, album_activity) and the close button |
| `album_edit` | `dialog` | description and order (the sorts, module sorts included); its save replies `relist` |
| `album_add` | `dialog` | add the files it was opened for (`filenames`, or the editor's `filename`) to an album picked or named |
| `album_file` | `area:editor_fields` | the open file's albums in the editor: open one, remove it (x), + Add to album |
| button `album_add` | `bulk_primary` | opens `album_add` for the selection |

Other modules extend the list through the service: `register_enricher` (a line under an
album, album_activity's counts), `register_decorator` (a badge and buttons: ownership's
privacy badge and Share dialog) and `register_sort` (an order offered in Edit album:
rating's). With the module off none of these panels, the button or the scope exists, so
no front end shows an album control.
