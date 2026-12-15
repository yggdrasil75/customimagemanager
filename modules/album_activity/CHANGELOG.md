# album_activity changelog

## 1.1.0

- Requires the albums module: albums, members and access levels come from the albums service (`level`, `exists`, `is_member`, `register_enricher`) instead of core album calls and the core's album tables.
- Error messages are translated (`msg.*` in locales/en.json).
