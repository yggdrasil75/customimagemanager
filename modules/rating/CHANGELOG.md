# rating changelog

## 1.2.0

- Reads and writes the rating through the metadata service (`metadata.read` / `metadata.write` with `exif:` keys) instead of importing the metadata package; `stars.py` is pure conversion.
- New service calls `files_rated(column, max_stars)` for other modules' SQL and `read(rel)` for the file's own rating.
- A rebuilt sidecar gets the rating back.
- The rating sorts are offered as album orders through the albums service's `register_sort` instead of a page script hook.
- The no-model note is translated.
- The `rating:` / `-rating:` / `is:rated` search tokens need read on `rating`; `/api/iqa_models` needs read on `ai.iqa`.
- The stars and Clear need write on `rating`, Rate / Rate selected / Rate library write on `ai.iqa`: a reader sees the rating but cannot change it.

## 1.3.0

- Rate selected and Rate library are declared buttons; the scan of the open file takes `filename` and answers with a message. The desktop app gets a stars strip.
- No script of its own any more: the tile badge is a declared tile badge (your stars amber, the estimate muted) fed by rating_stars_user / rating_stars_est, and the stars of the open file are the declared strip on both front ends (lit stars amber). A set answers with the tile's new fields (reply `tiles`), so only that tile is redrawn. rating.js and rating.css are no longer loaded.

## 1.3.1

- The stars of the open file are a star rating again

## 1.3.2

- The quality stars of the open file are in the editor's top (`area:editor_fields`, with the tags and albums), shown for every kind of file and on every controls tab, instead of in the AI tooling.

## 1.4.0

- Rate quality is an action (group Quality) for the file and the selection; the Rate / Rate selected buttons are gone (Rate library stays in Review).

## 1.4.1

- Reading the ratings of an existing library is the background job `rating_backfill` (priority 7).
