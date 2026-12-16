# music changelog

## 2.1.1

- Load order: loads after embedding, metasrc, metasrc_acoustid, metasrc_coverart, metasrc_musicbrainz_detail, rating, reorganize, tagging and task_pipeline when enabled (none of them is required).
- The Track, Album and Artist editors are read-only without write on `tab.music`; Reindex, Embed, Cluster and the lyrics Find buttons need write too.

## 2.1.2

- The Track controls tab declares `kinds=("audio",)`; the player's media mode no longer names its tab.
