# fetch changelog

## 1.0.1

- The API keys of import sources (Immich) are encrypted in the database (existing ones at the next start).

## 1.0.2

- Downloads run at priority 5; ones a user queued run as a live job (3) until the queue is empty, beside uploads instead of ahead of them. A download pauses between two files for more urgent work.
- Files of a download a user queued are converted with the uploads (priority 2), the others as bulk uploads (4).

## 1.0.3

- An importer can name the folder in the import folder it reads by default (`Importer(default_path=)`); it is made when it isn't there.
