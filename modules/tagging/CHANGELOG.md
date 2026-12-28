# tagging changelog

## 1.1.0

- `leaves(rel, suggestions=False)`: with `suggestions`, the leaves of suggested tags too.
- No longer loads after the music, video, comic and book metadata modules.
- Removed the unused `MWG_KW_NS` / `MWG_KW_URI` constants.

## 1.2.0

- The desktop app's Tags panel sits in the editor (like the page's tag box), and it gets Add tags / Remove tags on the selection (declared buttons that ask for the tags; the page keeps its bulk-bar box).

## 1.2.1

- Renaming a tag, rewriting tags and the first fill of the tag table are jobs (`tag_rename`, `tag_rewrite`, `tagging_backfill`).
