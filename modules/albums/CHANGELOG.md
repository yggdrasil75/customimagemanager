# albums changelog

## 1.0.0

- New module: albums moved out of the core. Owns the `albums` and `album_members` tables (same schema; the retired `files.albums` column is folded in once and blanked).
- Membership lives in each file's sidecar as mwg-coll:Collections: the module registers the metadata package's `albums` sidecar part and mirrors it into `album_members`. With the module off, mwg-coll is carried over untouched.
- The `albums` service (names, members, `files_in` SQL for other modules, create / rename / delete / add / remove, cover, description, sort and order, access levels) with `register_enricher`, `register_decorator` and `register_sort` for other modules.
- The `tab.albums` feature with `list`, `of`, `add` and `remove` actions, the `/api/albums*` routes, the gallery's `album` listing scope and order, and the `album:` / `-album:` search tokens.
- UI declared with the UI kit: the Albums tab, the album banner over the grid (description, order, remove, set cover, drag to reorder), the Edit album and Add to album dialogs, the editor's album strip and the bulk Album button.
- Keeps album membership through sync, sidecar rebuild (including names salvaged from a broken sidecar), rename and delete; a background pass rereads files indexed since the last pass.
- A sidecar that exiv2 rejects never clears a file's album membership: writes carry its albums verbatim, re-reads leave the mirror alone and membership changes are refused.
- Access errors of the feature actions are translated.

## 1.0.1

- The album backfill is the job `albums_backfill` (background, priority 7): it pauses while live work runs.
- Reordering an album, a library sync and a sidecar rebuild write each row on its own: other writers no longer wait while files are written.
