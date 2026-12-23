# shared_links changelog

## 1.0.1

- Album links read their files from the albums service (none while it is off); the album share button appears only while the albums module is on.
- Descriptions are read through the metadata service without a fallback.
- Load order: loads after albums, ownership and tagging when enabled (none of them is required).

## 1.0.2

- The key that signs unlocked links is encrypted in app_config.json.
