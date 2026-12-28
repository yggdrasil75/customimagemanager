# family_share changelog

## 1.0.1

- Album rules and album membership of shared and received files go through the albums service; with the albums module off, album rules match nothing.
- Descriptions and sidecars go through the metadata service without fallbacks.
- Load order: loads after albums, model_share and tagging when enabled (none of them is required).
- The device pairing client service is offered only to requesters who may read `settings.family_devices`, the permission its routes need.

## 1.1.0

- Improved linking to upload script using --pair

## 1.1.1

- This server's private key is encrypted in app_config.json. Losing secret.key (beside app_config.json) means pairing again.

## 1.2.0

- Phone API: `books/sync` (the account's reading position and bookmarks), `books/progress`, `books/bookmarks` and `books/bookmarks/delete`. The app's book page shows them and changes them, both ways with the web reader.

## 1.2.1

- Saving one row in Peer share or My devices keeps what is typed in the other rows.
- The window's Save also saves rows that still have unsaved edits.
- A setting the server refuses stays unsaved and the message says why.

## 1.2.2

- A device's outgoing items are found through an index when it is removed.
- A phone screen in use has priority 0, a video 1, music 2. A screen nobody touched for a minute, backups, downloads, read-ahead and other instances' calls are background work, for the database and the models too.
- Backups of under 100 files go with the other uploads (priority 2), bigger ones after them (4), and are queued while something more urgent runs.
- The app says what a request is for in `X-CIM-Use`, and the size of a backup in `X-Upload-Count` (see PHONE_API.md).
