# music changelog

## 2.1.1

- Load order: loads after embedding, metasrc, metasrc_acoustid, metasrc_coverart, metasrc_musicbrainz_detail, rating, reorganize, tagging and task_pipeline when enabled (none of them is required).
- The Track, Album and Artist editors are read-only without write on `tab.music`; Reindex, Embed, Cluster and the lyrics Find buttons need write too.

## 2.1.2

- The Track controls tab declares `kinds=("audio",)`; the player's media mode no longer names its tab.

## 2.1.3

- The track playing or edited in the player is the open file: the top of the editor shows its description, tags, albums and quality.
- A picked album or artist shows in the top of the editor with its description, editable there.
- Saving only a description (no `fields`) no longer locks fields on every track.
- Editing a track outside the Music folders no longer adds it to the library, which listed it twice in the gallery.

## 2.1.4

- Security: `/api/music/stream` sandboxes a file that is no audio or video (an SVG, an HTML book), so its scripts don't run on this site.

## 2.1.5

- The controls tab no longer passes `mode_tab`, which follows from its `kinds` or its left tab.

## 2.1.6

- Reindex, Embed, Identify, the import of uploaded songs and the cover backfill are jobs (`music_index`, `music_embed`, `music_identify`, `music_import`, `music_covers`) with a priority in Settings -> Stats & jobs.
- The import queue (`music_import`) and the delayed similar-songs update are run by the thread manager.
- Old plays are found through an index.

## 2.1.7

- The check of what a sound file's bytes are (`audio_id.py`) moved to the core, which uses it with this module off too.

## 2.1.8

- Search: a slow answer no longer replaces the results of a newer search.

## 2.1.9

- Listed songs name their picture (`thumb_url`), so the desktop app shows it too.