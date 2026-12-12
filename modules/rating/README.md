# rating

The only module that knows what a star rating is. Everything else asks it (service or
feature) and never writes a rating itself; the core has no rating column, metadata
field, search token, sort key or UI. (A module that needs ratings inside its own SQL,
the archive policy or the IQA trainers, reads `ratings.user_stars`.)

## In the file

A user rating is 1..5 stars; 0 / none is "unrated". The file is the source of truth:

- Read: EXIF `RatingPercent` (0..100, / 20), else EXIF `Rating` (0..10 half stars, this
  app's convention; other values are a "likes" count and ignored), else the folded XMP
  rating (`acdsee:Rating` > `dex:Rating`).
- Write: `Rating` = stars x 2 and `RatingPercent` = stars x 20 together, through
  `host.update_file(exif=...)`; clearing deletes both.

The IQA estimate (0..5 in half stars, from the picked `iqa` model) is never written to
the file: it is a DB cache, recomputable. Your rating always wins over it.

## Service `rating` (trusted; `host.get_service("rating")`, None while off)

```python
rs.get(rel) -> {"stars": 1..5 | None, "iqa": float | None, "user": bool, "effective": ...}
rs.get_many(rels) -> {rel: record}          # files with a ratings row; no file reads
rs.user_stars(rels=None) -> {rel: stars}    # the rated ones among rels (None: the library)
rs.set(rel, stars) -> {"success", "stars", "changed", "error"?}   # None / 0 clears
rs.set_iqa(rel, stars, raw=None, model=None, commit=False)      # an IQA estimate
rs.refresh(rel, abs_path=None) -> stars     # re-read the file into the mirror
rs.rebuild(rel_paths=None)                  # refresh these files (None: all)
```

`service.EFFECTIVE_SQL` / `service.USER_SQL` are the ratings of `files` rows as SQL
expressions, for a module's own query.

## Feature `rating` ("Star ratings (write=rate)", section annotations)

Default write, viewers read, uploaders blocked. Actions `get` (read) and `set` (write),
same signatures as the service: `host.feature_api("rating").set(rel, 4)` runs as the
requester (FeatureDenied when they may not; a file the access policies keep them from
writing raises PermissionError). Scoring with an IQA model is the separate `ai.iqa`.

## Table

`ratings(rel_path, user_stars, iqa_stars, iqa_raw, iqa_model)`, mirrored: `user_stars`
is re-read from the file on file.indexed, on a file.metadata_changed that touched a
rating field and on a sync pull; repointed on file.renamed, dropped on file.deleted;
read for every file in the background once per install (setting `rating_backfilled`,
for a library indexed while the module was off). At
startup the rows of vanished files are pruned, and a library from before the module
owned ratings has its files columns (`rating` / `rating_user`, `iqa_*`, the older
`iqa_manual`) folded in once and blanked, so a later clear is not undone.

## Search

`rating:>=4`, `rating:3..5`, `-rating:` (yours, else the IQA estimate; unrated files
never match), `is:rated` / `is:unrated` (a rating you set or not), sort key
`sort:rating` (unrated last). The search module's filter builder shows its rating row
only while `rating:` is registered.

## Listing rows and /api/metadata (file enricher)

`rating` (your stars or null), `rating_user` (bool), `rating_iqa` (the estimate) and
`effective_rating` (yours, else the estimate), for files with a ratings row.

## Routes

| route | |
|---|---|
| `POST /api/rating/set {filename, stars}` | your rating (null / 0 clears); `/api/iqa_set` is the old name |
| `POST /api/iqa_scan {filenames? folder? force?}` | score with the picked IQA model |
| `POST /api/quality_sweep {...}` | score and flag junk for review |
| `GET /api/iqa_models` | the IQA providers |

## Web page (static/rating.js, rating.css)

The tile badge (a gallery tile hook: amber = yours, muted = estimated), the star
control and "Rate" in the `ai_tools` area, "Rate selected" in `gallery_bulk`, "Rate
library" in `review_actions`. `window.ratingSet(filename, stars)` writes one rating.

## Other

The pipeline stage `rate`, the IQA background sweep (Settings -> Models), the
`iqa_model` setting. Other modules: tiering orders by `user_stars`, the library
pipeline's `min_rating`, reorganize's `{rating}`, the pipeline's Start.metadata
`rating` and dedup's comparison all come through the service or feature.
