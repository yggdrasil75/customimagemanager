# metasrc_tmdb_tv changelog

## 1.0.1

- The API key and the access token: each is never sent to the browser or the desktop app again (the box says that one is saved; type to replace it, Remove clears it) and is encrypted in app_config.json.
- A key is trimmed, an empty one is the default (none), and one with spaces or line breaks in it is refused.
