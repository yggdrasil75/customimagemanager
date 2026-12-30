# integrity changelog

## 1.1.0

- Fixing wrong size tags writes through core `update_file` (the metadata package is the one writer); the module only reads with pyexiv2. A size tag in a `.xmp` or `.exv` sidecar is corrected there.
- Error messages and the Info rows are translated.
- Load order: loads after books, notifications and tagging when enabled (none of them is required).
- The Info section shows only to requesters who may read `settings.integrity`.
- The Review pane's file health sections are read-only without write on their feature (`settings.integrity` for the issues, `tab.review` for damaged files and wrong size tags); Delete needs write on `data.delete`.
- Purging an invalid file raises `file.before_trash` before `file.trash`, so other modules add the files that go along (a motion photo's companion).

## 1.2.0

- Settings -> Integrity checks' tools are a declared panel every front end draws: the passes' progress, the media walk, open issue counts, Check everything now, Show issues in Review and Database backups.
- integrity.js is no longer loaded; `/api/integrity/recheck` answers with a message.

## 1.3.0

- Damaged pictures the encoder refuses are kept as uploaded when part of them still shows, and listed in Review -> Corrupt files at once.
- Repairing a picture keeps its EXIF and turns it upright.

## 1.3.1

- Checks run at priority 8 and end early whenever a more urgent job wants to run; repairs a user asked for run live (4).
- The helper threads of the damage check belong to its job.

## 1.3.2

- Originals kept by a repair and the quarantine are listed in Settings -> Storage.