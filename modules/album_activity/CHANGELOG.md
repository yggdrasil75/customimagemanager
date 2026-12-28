# album_activity changelog

## 1.1.0

- Requires the albums module: albums, members and access levels come from the albums service (`level`, `exists`, `is_member`, `register_enricher`) instead of core album calls and the core's album tables.
- Error messages are translated (`msg.*` in locales/en.json).

## 1.1.1

- A library sync writes each file's rows on its own, so other writers no longer wait while files are read.
- Rows are found by file through an index (deleting, renaming).
