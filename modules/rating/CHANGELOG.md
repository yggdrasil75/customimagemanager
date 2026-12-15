# rating changelog

## 1.2.0

- Reads and writes the rating through the metadata service (`metadata.read` / `metadata.write` with `exif:` keys) instead of importing the metadata package; `stars.py` is pure conversion.
- New service calls `files_rated(column, max_stars)` for other modules' SQL and `read(rel)` for the file's own rating.
- A rebuilt sidecar gets the rating back.
- The rating sorts are offered as album orders through the albums service's `register_sort` instead of a page script hook.
- The no-model note is translated.
- The `rating:` / `-rating:` / `is:rated` search tokens need read on `rating`; `/api/iqa_models` needs read on `ai.iqa`.
- The stars and Clear need write on `rating`, Rate / Rate selected / Rate library write on `ai.iqa`: a reader sees the rating but cannot change it.
